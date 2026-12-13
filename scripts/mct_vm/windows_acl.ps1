# Invoked ONLY on the trusted teacher PC. All filesystem paths are UNC C$.
# Windows PowerShell 5.1 / .NET Framework; do not use WinRM or target scripts.
param([Parameter(Mandatory=$true)][string]$Action,
      [Parameter(Mandatory=$true)][string]$Arg1,
      [Parameter(Mandatory=$true)][string]$Arg2,
      [string]$VM, [string]$StudentSid)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$Admin = 'S-1-5-32-544'
$System = 'S-1-5-18'
$Users = 'S-1-5-32-545'
Add-Type -Path (Join-Path $PSScriptRoot 'windows_security.cs')
$TrustedInstaller = 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464'
function SID($value) { [Security.Principal.SecurityIdentifier]::new($value) }
function Get-ItemSafe($path, [switch]$Required) {
    try { $item = Get-Item -LiteralPath $path -Force -ErrorAction Stop }
    catch [System.Management.Automation.ItemNotFoundException] {
        if ($Required) { throw }
        return $null
    }
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Reparse point: $path" }
    return $item
}
function New-Descriptor([bool]$dir, [string]$kind) {
    if ($dir) { $acl = [Security.AccessControl.DirectorySecurity]::new() }
    else { $acl = [Security.AccessControl.FileSecurity]::new() }
    $acl.SetOwner((SID $Admin))
    $acl.SetAccessRuleProtection($true,$false)
    $inherit = if ($dir) { 'ContainerInherit,ObjectInherit' } else { 'None' }
    foreach ($s in @($Admin,$System)) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new((SID $s),'FullControl',$inherit,'None','Allow'))
    }
    if ($kind -eq 'root') {
        # Read/traverse this directory only; never grant Create or DeleteChild.
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new((SID $Users),'ReadAndExecute','None','None','Allow'))
    }
    if ($kind -eq 'student') {
        if ($dir) {
            # Directory itself cannot be deleted/replaced by the student.
            # Descendants created by VMware receive Modify, including delete.
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new((SID $StudentSid),'ReadAndExecute,CreateFiles,CreateDirectories','None','None','Allow'))
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new((SID $StudentSid),'Modify','ContainerInherit,ObjectInherit','InheritOnly','Allow'))
        } else {
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new((SID $StudentSid),'Modify','None','None','Allow'))
        }
    }
    if ($kind -eq 'student-emergency') {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new((SID $StudentSid),'FullControl',$inherit,'None','Allow'))
    }
    return $acl
}
function Rules($acl) {
    @($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) | ForEach-Object {
        '{0}:{1}:{2}:{3}:{4}:{5}' -f $_.IdentityReference.Value,[int]$_.FileSystemRights,[int]$_.InheritanceFlags,[int]$_.PropagationFlags,[int]$_.AccessControlType,$_.IsInherited
    } | Sort-Object)
}
function Assert-ACL($item, [string]$kind) {
    if ($null -eq $item) { throw 'Required item missing' }
    $meta = [MctFileSecurity]::Inspect($item.FullName)
    if ([bool]($meta.Attributes -band 0x10) -ne [bool]$item.PSIsContainer -or (-not $item.PSIsContainer -and $meta.Links -ne 1)) { throw "Unexpected file type/link count: $($item.FullName)" }
    $actual = if ($item.PSIsContainer) { [Security.AccessControl.DirectorySecurity]::new() } else { [Security.AccessControl.FileSecurity]::new() }
    $actual.SetSecurityDescriptorSddlForm($meta.Sddl)
    $wanted = New-Descriptor $item.PSIsContainer $kind
    $owner = $actual.GetOwner([Security.Principal.SecurityIdentifier]).Value
    if ($owner -notin @($Admin,$System) -or -not $actual.AreAccessRulesProtected -or
        (Compare-Object @(Rules $actual) @(Rules $wanted))) {
        throw "Unexpected ACL/owner: $($item.FullName) $($actual.Sddl)"
    }
}
function Set-Descriptor($item,[string]$kind) {
    $item.SetAccessControl((New-Descriptor $item.PSIsContainer $kind))
    Assert-ACL (Get-ItemSafe $item.FullName) $kind
}
function Ensure-Directory($path,[string]$kind,[bool]$create) {
    $item = Get-ItemSafe $path
    if ($null -eq $item -and $create) {
        # ACL passed atomically at creation, not retrofitted to an untrusted tree.
        [void][IO.Directory]::CreateDirectory($path,(New-Descriptor $true $kind))
        $item = Get-ItemSafe $path
    }
    if ($null -eq $item -or -not $item.PSIsContainer) { throw "Missing/non-directory: $path" }
    Assert-ACL $item $kind
}
function Write-ErrorDetails([System.Management.Automation.ErrorRecord]$record) {
    [Console]::Error.WriteLine("ErrorId=$($record.FullyQualifiedErrorId); Category=$($record.CategoryInfo)")
    for ($ex = $record.Exception; $null -ne $ex; $ex = $ex.InnerException) {
        [Console]::Error.WriteLine(('{0}; HRESULT=0x{1:X8}; Message={2}' -f $ex.GetType().FullName,$ex.HResult,$ex.Message))
    }
    [Console]::Error.WriteLine("Position: $($record.InvocationInfo.PositionMessage)")
    [Console]::Error.WriteLine("ScriptStackTrace: $($record.ScriptStackTrace)")
}
function Assert-Parent($path) {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    try {
        # The share root is required, unlike not-yet-created child directories.
        # Preserve ItemNotFoundException rather than replacing it with null.
        $item = Get-ItemSafe $path -Required
        if ($null -eq $item) { throw "Invalid C$ root (Get-Item returned null): $path" }
        if (-not $item.PSIsContainer) {
            throw "Invalid C$ root (Type=$($item.GetType().FullName); PSIsContainer=$($item.PSIsContainer); Attributes=$($item.Attributes)): $path"
        }
    } catch {
        # Record the original failure before performing any further SMB access.
        [Console]::Error.WriteLine("C$ root lookup failed: Action=$Action; Path=[$path]; ElapsedMs=$($timer.ElapsedMilliseconds)")
        Write-ErrorDetails $_
        try {
            [Console]::Error.WriteLine("Context: Identity=$([Security.Principal.WindowsIdentity]::GetCurrent().Name); PSVersion=$($PSVersionTable.PSVersion); Is64BitProcess=$([Environment]::Is64BitProcess)")
        } catch {
            [Console]::Error.WriteLine("Context lookup failed: $_")
        }
        try {
            $attributes = [IO.File]::GetAttributes($path)
            [Console]::Error.WriteLine("Secondary .NET GetAttributes probe: OK; Attributes=$attributes")
        } catch {
            [Console]::Error.WriteLine("Secondary .NET GetAttributes probe: failed")
            Write-ErrorDetails $_
        }
        # The secondary probe is diagnostic only: never resume the deployment.
        throw
    }
    $acl = $item.GetAccessControl()
    $trusted = @($Admin,$System,$TrustedInstaller)
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $trusted) { throw "Untrusted volume owner: $($acl.Sddl)" }
    # DELETE_CHILD on the parent defeats a protected child ACL. Also refuse
    # principals that could change the parent ACL/owner. InheritOnly is harmless.
    $danger = [int]([Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles -bor
                    [Security.AccessControl.FileSystemRights]::ChangePermissions -bor
                    [Security.AccessControl.FileSystemRights]::TakeOwnership)
    foreach ($r in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
        if ($r.AccessControlType -eq 'Allow' -and $r.IdentityReference.Value -notin $trusted -and
            -not ($r.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -and
            ([int]$r.FileSystemRights -band $danger)) { throw "Unsafe volume parent ACL: $($acl.Sddl)" }
    }
}
function Assert-ProtectedFiles($dir) {
    # Only ordinary single-link files in privileged working directories. A
    # preexisting untrusted tree is not rehabilitated by changing its ACL.
    foreach ($entry in Get-ChildItem -LiteralPath $dir -Force) {
        $item = Get-ItemSafe $entry.FullName
        if ($item.PSIsContainer) { throw "Unexpected staging/tools directory: $($item.FullName)" }
        if ($dir -eq $tools -and $item.Name -notmatch '^(zstd\.exe|mct-unpack-[a-z][a-z0-9-]*[0-9]{2}-[0-9]+\.cmd)$') { throw "Unexpected tool: $($item.FullName)" }
        $meta = [MctFileSecurity]::Inspect($item.FullName)
        if ($meta.Links -ne 1 -or ($meta.Attributes -band 0x10)) { throw "Unexpected privileged file type/link count: $($item.FullName)" }
        $acl = [Security.AccessControl.FileSecurity]::new()
        $acl.SetSecurityDescriptorSddlForm($meta.Sddl)
        $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
        if ($owner -notin @($Admin,$System,[Security.Principal.WindowsIdentity]::GetCurrent().User.Value)) { throw "Unexpected privileged file owner: $($item.FullName) $($acl.Sddl)" }
        foreach ($r in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
            if ($r.IdentityReference.Value -notin @($Admin,$System) -or $r.AccessControlType -ne 'Allow') {
                throw "Unexpected privileged file ACL: $($item.FullName) $($acl.Sddl)"
            }
        }
    }
}
try {
    if ($Action -eq 'resolve') {
        $domain = $Arg1; $user = $Arg2
        if ($domain -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,62}$' -or $user -notmatch '^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$') { throw 'Invalid account' }
        $translated = [Security.Principal.NTAccount]::new($domain,$user).Translate([Security.Principal.SecurityIdentifier])
        # Search the current AD domain and compare the actual SID, not merely a name.
        $searcher = [adsisearcher]"(&(objectCategory=person)(objectClass=user)(sAMAccountName=$user))"
        $searcher.PropertiesToLoad.AddRange(@('objectSid','userAccountControl'))
        $found = $searcher.FindAll()
        try {
            if ($found.Count -ne 1) { throw 'Account not uniquely resolved in AD' }
            $p = $found[0].Properties
            $actual = [Security.Principal.SecurityIdentifier]::new([byte[]]$p['objectsid'][0],0)
            if ($actual.Value -ne $translated.Value -or ([int]$p['useraccountcontrol'][0] -band 2)) { throw 'Disabled or mismatched account' }
            Write-Output $actual.Value
        } finally { $found.Dispose(); $searcher.Dispose() }
        exit 0
    }
    if ($Arg1 -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,62}$' -or $Arg2 -notmatch '^C:\\[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$' -or
        $VM -notmatch '^[a-z][a-z0-9-]{0,60}[0-9]{2}$' -or $StudentSid -notmatch '^S-1-5-21-(\d+-){3}\d+$') { throw 'Invalid deployment arguments' }
    $share = '\\' + $Arg1 + '\C$\'
    $root = Join-Path $share $Arg2.Substring(3)
    $tools = Join-Path $root 'tools'
    $stage = Join-Path $root 'staging'
    $work = Join-Path $stage $VM
    $final = Join-Path $root $VM
    $disk = Join-Path $final ($VM+'.vmdk')
    $stagedDisk = Join-Path $work ($VM+'.vmdk')
    Assert-Parent $share
    $create = $Action -eq 'init'
    Ensure-Directory $root 'root' $create
    # Temporary exam-only recovery: no staging/tools access and no publish.
    if ($Action -eq 'emergency-acl') {
        function Emergency-State($item) {
            try { Assert-ACL $item 'student'; return 'student' }
            catch { Assert-ACL $item 'student-emergency'; return 'student-emergency' }
        }
        $folder = Get-ItemSafe $final -Required
        $file = Get-ItemSafe $disk -Required
        if (-not $folder.PSIsContainer -or $file.PSIsContainer) { throw 'Unexpected VM directory/disk type' }
        $folderKind = Emergency-State $folder
        $diskKind = Emergency-State $file
        if ($folderKind -eq 'student-emergency') {
            if ($diskKind -ne 'student-emergency') { throw 'Unexpected ACL in already relaxed VM; manual review required' }
            Write-Output 'Already relaxed; no ACL changes made'
            exit 0
        }
        # Never traverse or change unexpected student-created entries. VMware
        # must be completely closed, including any stale lock directories.
        $entries = @(Get-ChildItem -LiteralPath $final -Force)
        if ($entries.Count -ne 1 -or $entries[0].Name -ne ($VM+'.vmdk')) { throw "Unexpected VM contents (locks/snapshots/extra files); close VMware and review: $final" }
        $beforeFolder = [MctFileSecurity]::Inspect($final).Sddl
        $beforeDisk = [MctFileSecurity]::Inspect($disk).Sddl
        # Revalidate after collecting the exact descriptors used by the handle
        # operation; that operation will reject changed descriptors or links.
        Assert-ACL $folder $folderKind
        Assert-ACL $file $diskKind
        Write-Output "BEFORE directory: $beforeFolder"
        Write-Output "BEFORE disk: $beforeDisk"
        $folderDacl = (New-Descriptor $true 'student-emergency').GetSecurityDescriptorSddlForm([Security.AccessControl.AccessControlSections]::Access)
        $diskDacl = (New-Descriptor $false 'student-emergency').GetSecurityDescriptorSddlForm([Security.AccessControl.AccessControlSections]::Access)
        [MctFileSecurity]::EmergencyAcl($final,$disk,$beforeFolder,$beforeDisk,$folderDacl,$diskDacl,($diskKind -eq 'student'))
        Assert-ACL (Get-ItemSafe $final -Required) 'student-emergency'
        Assert-ACL (Get-ItemSafe $disk -Required) 'student-emergency'
        Write-Output 'FullControl verified on VM directory and disk'
        exit 0
    }
    Ensure-Directory $tools 'admin' $create
    Ensure-Directory $stage 'admin' $create
    Ensure-Directory $work 'admin' $create
    Assert-ProtectedFiles $tools
    Assert-ProtectedFiles $work
    if ($Action -eq 'init') { exit 0 }
    function VM-State {
        $existing = Get-ItemSafe $final
        if ($null -eq $existing) { return 'missing' }
        if (-not $existing.PSIsContainer) { throw "VM path is not a directory: $final" }
        Assert-ACL $existing 'student'
        $vmdk = Get-ItemSafe $disk
        if ($null -eq $vmdk) {
            if (@(Get-ChildItem -LiteralPath $final -Force).Count) { throw "Missing disk with unexpected VM contents: $final" }
            return 'empty'
        }
        if ($vmdk.PSIsContainer) { throw "VM disk is not a file: $disk" }
        Assert-ACL $vmdk 'student'
        return 'ready'
    }
    function Check-Replace {
        if ((VM-State) -in @('missing','empty')) { return }
        $entries = @(Get-ChildItem -LiteralPath $final -Force)
        if ($entries.Count -ne 1 -or $entries[0].Name -ne ($VM+'.vmdk')) { throw "VM has lock/snapshot/extra files; manual review: $final" }
        # Exclusive open checks for current use. Does not detect a suspended VM
        # with state in the external VMX directory: maintenance window required.
        $stream = [IO.File]::Open($disk,'Open','ReadWrite','None')
        $stream.Dispose()
    }
    if ($Action -eq 'state') { Write-Output (VM-State); exit 0 }
    if ($Action -eq 'check-replace') { Check-Replace; exit 0 }
    if ($Action -ne 'publish') { throw "Unknown action: $Action" }
    Check-Replace
    $source = Get-ItemSafe $stagedDisk
    if ($null -eq $source -or $source.PSIsContainer) { throw 'Missing staged disk' }
    # Build the final directory while it is still administrator-only, then
    # publish on the same volume. Never write into a student-controlled path.
    $incoming = Join-Path $stage ($VM+'.incoming-'+[Guid]::NewGuid().ToString('N'))
    Ensure-Directory $incoming 'admin' $true
    $incomingDisk = Join-Path $incoming ($VM+'.vmdk')
    [IO.File]::Move($stagedDisk,$incomingDisk)
    $old = $null
    if ((VM-State) -ne 'missing') {
        $old = Join-Path $stage ($VM+'.retired-'+[Guid]::NewGuid().ToString('N'))
        # Revoke access to the directory itself; never recurse into old user data.
        $existing = Get-ItemSafe $final
        Assert-ACL $existing 'student'
        $current = [MctFileSecurity]::Inspect($final).Sddl
        # The no-follow handle prevents accidentally changing the ACL of a
        # junction target if the old VM directory is unusual.
        [MctFileSecurity]::RevokeDirectory($final,$current,(New-Descriptor $true 'admin').GetSecurityDescriptorSddlForm([Security.AccessControl.AccessControlSections]::Access))
        Assert-ACL (Get-ItemSafe $final) 'admin'
        [IO.Directory]::Move($final,$old)
    }
    # Fail closed on any error; incomplete/retired trees remain for inspection.
    [IO.Directory]::Move($incoming,$final)
    Set-Descriptor (Get-ItemSafe $disk) 'student'
    Set-Descriptor (Get-ItemSafe $final) 'student'
    if ((VM-State) -ne 'ready') { throw 'Publish verification failed' }
    if ($old) {
        # Delete only the old disk entry and the now-empty directory. No
        # recursive deletion and no execution of anything in a retired VM.
        $oldDisk = Join-Path $old ($VM+'.vmdk')
        $entries = @(Get-ChildItem -LiteralPath $old -Force)
        if ($entries.Count -gt 1 -or ($entries.Count -eq 1 -and $entries[0].Name -ne ($VM+'.vmdk'))) { throw "Retired tree needs manual cleanup: $old" }
        if ($entries.Count -eq 1) {
            $item = Get-ItemSafe $oldDisk
            if ($item.PSIsContainer) { throw "Unexpected retired directory: $oldDisk" }
            [IO.File]::Delete($oldDisk)
        }
        [IO.Directory]::Delete($old,$false)
    }
} catch { [Console]::Error.WriteLine($_.ToString()); exit 1 }
