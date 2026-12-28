# Invoked ONLY on the trusted teacher PC. All filesystem paths are UNC C$.
# Windows PowerShell 5.1 / .NET Framework; do not use WinRM or target scripts.
param([Parameter(Mandatory=$true)][string]$Action,
      [Parameter(Mandatory=$true)][string]$Arg1,
      [Parameter(Mandatory=$true)][string]$Arg2,
      [string]$VM, [string]$StudentSid, [string]$ExpectedSha, [string]$Publication)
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
function Assert-ProtectedFile($item) {
    $meta = [MctFileSecurity]::Inspect($item.FullName)
    if ($item.PSIsContainer -or $meta.Links -ne 1 -or ($meta.Attributes -band 0x10)) { throw "Unexpected privileged file type/link count: $($item.FullName)" }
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
function Assert-ProtectedFiles($dir) {
    # Only ordinary single-link files in privileged working directories. A
    # preexisting untrusted tree is not rehabilitated by changing its ACL.
    foreach ($entry in Get-ChildItem -LiteralPath $dir -Force) {
        $item = Get-ItemSafe $entry.FullName -Required
        if ($dir -eq $tools -and $item.Name -notmatch '^(zstd\.exe|mct-unpack-[a-z][a-z0-9-]*[0-9]{2}-[0-9]+\.cmd)$') { throw "Unexpected tool: $($item.FullName)" }
        Assert-ProtectedFile $item
    }
}
function VM-State([switch]$AllowAdminFolder) {
    $existing = Get-ItemSafe $final
    if ($null -eq $existing) { return 'missing' }
    if (-not $existing.PSIsContainer) { throw "VM path is not a directory: $final" }
    try { Assert-ACL $existing 'student' }
    catch {
        if (-not $AllowAdminFolder) { throw }
        # An interrupted cleanup may already have revoked directory access.
        Assert-ACL $existing 'admin'
    }
    $vmdk = Get-ItemSafe $disk
    if ($null -eq $vmdk) {
        if (@(Get-ChildItem -LiteralPath $final -Force).Count) { throw "Missing disk with unexpected VM contents: $final" }
        return 'empty'
    }
    if ($vmdk.PSIsContainer) { throw "VM disk is not a file: $disk" }
    try { Assert-ACL $vmdk 'student' }
    catch {
        if (-not $AllowAdminFolder) { throw }
        Assert-ACL $existing 'admin'
        Assert-ProtectedFile $vmdk
    }
    return 'ready'
}
function Check-Replace([switch]$AllowAdminFolder) {
    if ((VM-State -AllowAdminFolder:$AllowAdminFolder) -in @('missing','empty')) { return }
    $entries = @(Get-ChildItem -LiteralPath $final -Force)
    if ($entries.Count -ne 1 -or $entries[0].Name -ne ($VM+'.vmdk')) { throw "VM has lock/snapshot/extra files; manual review: $final" }
    # Exclusive open checks for current use. Does not detect a suspended VM
    # with state in the external VMX directory: maintenance window required.
    $stream = [IO.File]::Open($disk,'Open','ReadWrite','None')
    $stream.Dispose()
}
function Revoke-VMDirectory([switch]$AllowAdminFolder) {
    $existing = Get-ItemSafe $final -Required
    try { Assert-ACL $existing 'student' }
    catch {
        if (-not $AllowAdminFolder) { throw }
        Assert-ACL $existing 'admin'
        return
    }
    $current = [MctFileSecurity]::Inspect($final).Sddl
    Assert-ACL $existing 'student'
    # The no-follow handle prevents changing a junction target's ACL.
    [MctFileSecurity]::RevokeDirectory($final,$current,(New-Descriptor $true 'admin').GetSecurityDescriptorSddlForm([Security.AccessControl.AccessControlSections]::Access))
    Assert-ACL (Get-ItemSafe $final -Required) 'admin'
}
function Check-CleanupFile($item) {
    Assert-ProtectedFile $item
    $stream = [IO.File]::Open($item.FullName,'Open','Read','None')
    $stream.Dispose()
}
function Remove-CheckedFile($path) {
    $item = Get-ItemSafe $path -Required
    Check-CleanupFile $item
    [IO.File]::Delete($path)
    Write-Output "DELETED $path"
}
function Cleanup-VM([bool]$apply) {
    # Never create directories or repair unexpected security descriptors.
    if ($null -eq (Get-ItemSafe $root)) { Write-Output "Already clean: $root absent"; return }
    Ensure-Directory $root 'root' $false

    $stageFiles = @()
    $toolFiles = @()
    $workExists = $false
    if ($null -ne (Get-ItemSafe $stage)) {
        Ensure-Directory $stage 'admin' $false
        $interrupted = @(
            Get-ChildItem -LiteralPath $stage -Force | Where-Object {
                $_.Name -like ($VM+'.incoming-*') -or $_.Name -like ($VM+'.retired-*')
            }
        )
        if ($interrupted.Count) { throw "Interrupted publication needs manual review: $($interrupted.FullName -join ', ')" }
        if ($null -ne (Get-ItemSafe $work)) {
            Ensure-Directory $work 'admin' $false
            $workExists = $true
            $allowed = @('.vmdk.zst','.vmdk.zst.sha256','.vmdk.zst.deployed.exam.sha256',
                         '.vmdk.zst.deployed.exam.unverified','.vmdk.zst.sha256.remote','.vmdk','.vmdk.tmp') | ForEach-Object { $VM+$_ }
            foreach ($entry in Get-ChildItem -LiteralPath $work -Force) {
                if ($entry.Name -eq 'task.pending') { throw "Uncertain SYSTEM task; inspect before cleanup: $($entry.FullName)" }
                if ($entry.Name -notin $allowed) { throw "Unexpected staging entry: $($entry.FullName)" }
                $item = Get-ItemSafe $entry.FullName -Required
                Check-CleanupFile $item
                $stageFiles += $item.FullName
            }
        }
    }
    if ($null -ne (Get-ItemSafe $tools)) {
        Ensure-Directory $tools 'admin' $false
        foreach ($entry in Get-ChildItem -LiteralPath $tools -Force) {
            if ($entry.Name -notlike ('mct-unpack-'+$VM+'-*')) { continue }
            if ($entry.Name -notmatch ('^mct-unpack-'+[regex]::Escape($VM)+'-[0-9]+\.cmd$')) {
                throw "Unexpected VM unpack tool: $($entry.FullName)"
            }
            $item = Get-ItemSafe $entry.FullName -Required
            Check-CleanupFile $item
            $toolFiles += $item.FullName
        }
    }
    # Use the same ACL, content and exclusive-open checks as replacement.
    Check-Replace -AllowAdminFolder
    # Match the protected deployment marker, not a mutable student disk hash.
    if ($ExpectedSha -cnotmatch '^[0-9a-f]{64}$') { throw 'Invalid expected cleanup checksum' }
    $markers = @($stageFiles | Where-Object { $_ -match '\.deployed\.exam\.(sha256|unverified)$' })
    if ($markers.Count -gt 1) { throw 'Conflicting deployment markers' }
    if ($markers.Count -eq 1) {
        if ([IO.File]::ReadAllText($markers[0]).Trim() -cne ($ExpectedSha + ' ' + $StudentSid)) {
            throw 'Deployment belongs to a different image/account; refusing cleanup'
        }
    } elseif ($null -ne (Get-ItemSafe $disk)) {
        throw 'Published disk has no matching protected deployment marker; refusing cleanup'
    }
    $finalExists = $null -ne (Get-ItemSafe $final)
    if (-not $finalExists -and -not $workExists -and -not $toolFiles.Count) {
        Write-Output 'Already clean: no VM or staging artifacts'
        return
    }
    if ($finalExists) {
        if ($null -ne (Get-ItemSafe $disk)) { Write-Output "SELECT $disk" }
        Write-Output "SELECT $final"
    }
    foreach ($path in @($stageFiles)+@($toolFiles)) { Write-Output "SELECT $path" }
    if ($workExists) { Write-Output "SELECT $work" }
    if (-not $apply) { Write-Output 'Dry run: no remote changes'; return }

    # Revalidate and revoke access before deleting the published disk. Never
    # recursively delete a student-writable tree, even after revocation.
    if ($finalExists) {
        Check-Replace -AllowAdminFolder
        Revoke-VMDirectory -AllowAdminFolder
        Check-Replace -AllowAdminFolder
        if ($null -ne (Get-ItemSafe $disk)) {
            [IO.File]::Delete($disk)
            Write-Output "DELETED $disk"
        }
        [IO.Directory]::Delete($final,$false)
        Write-Output "DELETED $final"
    }
    if ($workExists) {
        Ensure-Directory $stage 'admin' $false
        Ensure-Directory $work 'admin' $false
        if ($null -ne (Get-ItemSafe (Join-Path $work 'task.pending'))) { throw 'SYSTEM task guard appeared; cleanup stopped' }
        foreach ($path in $stageFiles) { Remove-CheckedFile $path }
        [IO.Directory]::Delete($work,$false)
        Write-Output "DELETED $work"
    }
    if ($toolFiles.Count) {
        Ensure-Directory $tools 'admin' $false
        foreach ($path in $toolFiles) { Remove-CheckedFile $path }
    }
    if ($null -ne (Get-ItemSafe $final) -or
        ($null -ne (Get-ItemSafe $stage) -and $null -ne (Get-ItemSafe $work))) {
        throw 'Cleanup verification failed: VM or staging directory remains'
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
    if ($Action -in @('cleanup-check','cleanup')) {
        Cleanup-VM ($Action -eq 'cleanup')
        exit 0
    }
    $create = $Action -eq 'init'
    Ensure-Directory $root 'root' $create
    Ensure-Directory $tools 'admin' $create
    Ensure-Directory $stage 'admin' $create
    Ensure-Directory $work 'admin' $create
    Assert-ProtectedFiles $tools
    Assert-ProtectedFiles $work
    if ($Action -eq 'init') { exit 0 }
    if ($Action -eq 'state') { Write-Output (VM-State); exit 0 }
    if ($Action -eq 'check-replace') { Check-Replace; exit 0 }
    if ($Action -notin @('publish','publish-new')) { throw "Unknown action: $Action" }
    if ($Action -eq 'publish-new' -and (VM-State) -eq 'ready') { throw 'Existing exam VM must be preserved' }
    Check-Replace
    $source = Get-ItemSafe $stagedDisk
    if ($null -eq $source -or $source.PSIsContainer) { throw 'Missing staged disk' }
    if ($Action -eq 'publish-new') {
        # No retirement/overwrite of an examination disk, even if a former
        # publication stopped before granting the student access.
        if ($null -ne (Get-ItemSafe $disk)) { throw 'Existing exam disk must be preserved' }
        if ($ExpectedSha -cnotmatch '^[0-9a-f]{64}$' -or $Publication -notin @('sha256','unverified')) {
            throw 'Invalid exam publication identity'
        }
        if ((VM-State) -eq 'empty') { Revoke-VMDirectory }
        Ensure-Directory $final 'admin' $true
        if (@(Get-ChildItem -LiteralPath $final -Force).Count) { throw 'Exam directory is not empty' }

        # Persist the protected identity BEFORE moving the disk. If interrupted
        # afterwards, cleanup can verify the exact same SHA/SID, even while the
        # directory/disk still have administrator-only permissions.
        $marker = Join-Path $work ($VM+'.vmdk.zst.deployed.exam.'+$Publication)
        $stream = [IO.File]::Open($marker,'CreateNew','Write','None')
        try {
            $bytes = [Text.Encoding]::ASCII.GetBytes($ExpectedSha+' '+$StudentSid+[Environment]::NewLine)
            $stream.Write($bytes,0,$bytes.Length)
            $stream.Flush($true)
        } finally { $stream.Dispose() }
        Assert-ProtectedFile (Get-ItemSafe $marker -Required)
        [IO.File]::Move($stagedDisk,$disk)
        Set-Descriptor (Get-ItemSafe $disk) 'student'
        Set-Descriptor (Get-ItemSafe $final) 'student'
        if ((VM-State) -ne 'ready') { throw 'Exam publish verification failed' }
        exit 0
    }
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
        Revoke-VMDirectory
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
