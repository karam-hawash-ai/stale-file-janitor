<#
  Registers (or removes) the daily Windows Scheduled Task that runs the janitor.
  Current user only, "run only when the user is logged on", no administrator rights needed.
  Normally called through:  python janitor.py install-schedule   (see janitor_schedule.py)

  Manual use:
    powershell -File scripts\register-task.ps1 -Execute "C:\Path\to\pythonw.exe" `
      -Arguments '"C:\path\to\janitor.py" --config "C:\path\janitor.json" run' -Time 03:30
    powershell -File scripts\register-task.ps1 -Uninstall
#>
param(
    [string]$TaskName = "StaleFileJanitor",
    [string]$Execute,
    [string]$Arguments,
    [string]$WorkingDirectory = "",
    [string]$Time = "03:30",
    [switch]$Uninstall,
    [switch]$DryRun
)
$ErrorActionPreference = "Stop"

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Output "Removed scheduled task $TaskName"
    } else {
        Write-Output "No scheduled task named $TaskName"
    }
    exit 0
}

if (-not $Execute -or -not $Arguments) { throw "-Execute and -Arguments are required" }
if (-not (Test-Path -LiteralPath $Execute)) { throw "Not found: $Execute" }

if ($DryRun) {
    Write-Output "DRY RUN: would register task '$TaskName' daily at $Time"
    Write-Output "  Execute:   $Execute"
    Write-Output "  Arguments: $Arguments"
    Write-Output "  WorkDir:   $WorkingDirectory"
    exit 0
}

$action = if ($WorkingDirectory) {
    New-ScheduledTaskAction -Execute $Execute -Argument $Arguments -WorkingDirectory $WorkingDirectory
} else {
    New-ScheduledTaskAction -Execute $Execute -Argument $Arguments
}
$at = [datetime]::ParseExact($Time, "HH:mm", [System.Globalization.CultureInfo]::InvariantCulture)
$trigger = New-ScheduledTaskTrigger -Daily -At $at -RandomDelay (New-TimeSpan -Minutes 30)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)
$me = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "Deletes temporary files and caches unused for N days (stale-file-janitor)." `
    -Force | Out-Null
Write-Output "Registered scheduled task $TaskName for $me, daily at $Time"
