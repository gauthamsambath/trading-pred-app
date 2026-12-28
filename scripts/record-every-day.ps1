# Starts the recorder by itself at 8:55 am every day. On holidays it closes again at once.
# To undo: Unregister-ScheduledTask -TaskName "BankNifty recorder"
$folder = Split-Path -Parent $PSScriptRoot
$uv = (Get-Command uv -ErrorAction Stop).Source
$action = New-ScheduledTaskAction -Execute $uv -Argument "run --no-dev collector record" -WorkingDirectory $folder
$trigger = New-ScheduledTaskTrigger -Daily -At "08:55"
$settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 12)
Register-ScheduledTask -TaskName "BankNifty recorder" -Action $action -Trigger $trigger `
    -Settings $settings -Force -ErrorAction Stop | Out-Null
Write-Host "Done. The recorder will start at 8:55 am each day while you are signed in to Windows."
