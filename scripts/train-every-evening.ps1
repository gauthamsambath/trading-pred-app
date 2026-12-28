# Runs the training by itself at 4:15 pm every day, after the recorder has finished.
# To undo: Unregister-ScheduledTask -TaskName "BankNifty training"
$folder = Split-Path -Parent $PSScriptRoot
$uv = (Get-Command uv -ErrorAction Stop).Source
$action = New-ScheduledTaskAction -Execute $uv -Argument "run --no-dev --extra engine engine evening" -WorkingDirectory $folder
$trigger = New-ScheduledTaskTrigger -Daily -At "16:15"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 4)
Register-ScheduledTask -TaskName "BankNifty training" -Action $action -Trigger $trigger `
    -Settings $settings -Force -ErrorAction Stop | Out-Null
Write-Host "Done. Training will run at 4:15 pm each day while you are signed in to Windows."
