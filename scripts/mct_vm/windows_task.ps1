# Local Task Scheduler COM client (RPC, not WinRM). No automatic triggers.
param([Parameter(Mandatory=$true)][string]$Payload)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$p = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Payload)) | ConvertFrom-Json
if ($p.pc -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,62}$' -or
    $p.name -notmatch '^MCT_SecureRollout_[A-Za-z0-9_.-]+$' -or
    $p.exe -notin @('C:\Windows\System32\cmd.exe','C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe')) {
    throw 'Invalid task arguments'
}
try {
    $svc = New-Object -ComObject Schedule.Service
    $svc.Connect([string]$p.pc)
    $folder = $svc.GetFolder('\')
    $def = $svc.NewTask(0)
    $def.RegistrationInfo.Description = 'NixOS-Bunny protected, on-demand rollout task'
    $def.Principal.UserId = 'SYSTEM'
    $def.Principal.LogonType = 5 # TASK_LOGON_SERVICE_ACCOUNT
    $def.Principal.RunLevel = 1
    $def.Settings.AllowDemandStart = $true
    $def.Settings.DisallowStartIfOnBatteries = $false
    $def.Settings.StopIfGoingOnBatteries = $false
    $def.Settings.ExecutionTimeLimit = 'PT' + ([int]$p.timeout + 30) + 'S'
    $action = $def.Actions.Create(0) # TASK_ACTION_EXEC
    $action.Path = [string]$p.exe
    $action.Arguments = [string]$p.args
    $action.WorkingDirectory = [string]$p.cwd
 } catch {
    # No registration call has occurred. The caller may safely use a fallback.
    ConvertTo-Json -InputObject @{not_started=$_.ToString()} -Compress
    exit 0
}
# TASK_CREATE only. Unique name; never overwrite another task.
$task = $folder.RegisterTaskDefinition([string]$p.name,$def,2,'SYSTEM',$null,5,$null)
$result = $null
try {
    $before = $task.LastRunTime
    $running = $task.Run($null)
    $deadline = [Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        $task = $folder.GetTask([string]$p.name)
        $state = [int]$task.State
        if ($state -notin @(2,4) -and $task.LastRunTime -ne $before) {
            $result = [int64]$task.LastTaskResult
            break
        }
        if ($deadline.Elapsed.TotalSeconds -ge [int]$p.timeout) { throw 'Task execution timed out' }
        Start-Sleep -Milliseconds ([int]$p.poll_ms)
    }
} finally {
    # Do not silently leave a running SYSTEM task behind. Stop only our own
    # task on failure; an uncertain cleanup is a hard failure of this PC.
    $task = $folder.GetTask([string]$p.name)
    if ([int]$task.State -in @(2,4)) {
        $task.Stop(0)
        $wait = [Diagnostics.Stopwatch]::StartNew()
        do {
            Start-Sleep -Milliseconds 200
            $task = $folder.GetTask([string]$p.name)
            if ($wait.Elapsed.TotalSeconds -ge 15) { throw 'Could not stop our rollout task; manual review required' }
        } while ([int]$task.State -in @(2,4))
    }
    $folder.DeleteTask([string]$p.name,0)
    $remaining = @($folder.GetTasks(1) | Where-Object { $_.Name -eq $p.name })
    if ($remaining.Count) { throw 'Task remains registered; manual review required' }
}
ConvertTo-Json -InputObject @{result=$result} -Compress
