# Creates (or updates) a Windows scheduled task that runs the tracker once a day.
# Usage, from the project folder:  powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -Time 13:00
param(
    [string]$Time = "13:00",
    [string]$TaskName = "Fahasa Tracker (daily)"
)
$root = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"   # no console window at night
if (-not (Test-Path $pythonw)) { throw "Virtual environment not found: run the setup steps in README.md first." }

$action   = New-ScheduledTaskAction -Execute $pythonw -Argument "-m fahasa_tracker run" -WorkingDirectory $root
$trigger  = New-ScheduledTaskTrigger -Daily -At $Time
# Run late if the PC was off at the set time; give up after 2 hours.
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "Daily snapshot of Fahasa best-seller pages (independent personal project)" -Force | Out-Null
Write-Host "Scheduled '$TaskName' daily at $Time. Logs: $root\logs"
