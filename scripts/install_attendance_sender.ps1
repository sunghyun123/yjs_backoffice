# Dev PC only: set up the attendance drop folder and the 5-minute sender task.
#   1) attendance_inbox\ folder (git-ignored) - put yesterday's Daou attendance xlsx here every morning
#   2) a dedicated ssh key (no passphrase) used only to send attendance to .76
#   3) a Task Scheduler task that runs scripts\send_attendance.py every 5 minutes (pythonw, no window)
# Prints the authorized_keys line to install on .76 (forced command = receive_attendance_export.py).
# Messages are ASCII on purpose: Windows PowerShell 5.1 reads BOM-less .ps1 files as cp949.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Target,   # user@192.168.0.76 (the account whose ssh login works on .76)
    [string]$TaskName = "YJS Attendance Sender",
    [int]$IntervalMinutes = 5
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
$pythonw = Join-Path $projectRoot ".venv\Scripts\pythonw.exe"
$sender = Join-Path $projectRoot "scripts\send_attendance.py"
$inbox = Join-Path $projectRoot "attendance_inbox"
$key = Join-Path $env:USERPROFILE ".ssh\yjs_attendance_ed25519"

foreach ($path in @($python, $pythonw, $sender)) {
    if (-not (Test-Path -LiteralPath $path)) { throw "Missing: $path" }
}

# openpyxl reads the xlsx on this PC only (the .76 server never needs it).
& $python -c "import openpyxl" 2>$null
if ($LASTEXITCODE -ne 0) {
    & $python -m pip install --quiet "openpyxl>=3.1,<4"
    if ($LASTEXITCODE -ne 0) { throw "pip install openpyxl failed" }
}

New-Item -ItemType Directory -Force -Path $inbox | Out-Null
New-Item -ItemType Directory -Force -Path (Split-Path $key) | Out-Null

if (-not (Test-Path -LiteralPath $key)) {
    # cmd /c: Windows PowerShell 5.1 drops an empty "" argument when calling native programs.
    cmd /c "ssh-keygen -q -t ed25519 -N `"`" -C yjs-attendance@dev-pc -f `"$key`""
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $key)) { throw "ssh-keygen failed" }
}
# Only the current user may read the private key (OpenSSH refuses keys others can read).
icacls $key /inheritance:r /grant:r "$($env:USERNAME):F" | Out-Null

$arguments = "`"$sender`" --target $Target --key `"$key`""
$action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory $projectRoot
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Force | Out-Null

$public = (Get-Content -LiteralPath "$key.pub" -Raw).Trim()
$receiver = 'command="C:\apps\yjs_backoffice\.venv\Scripts\python.exe C:\apps\yjs_backoffice\scripts\receive_attendance_export.py"'
Write-Output "OK  inbox folder : $inbox"
Write-Output "OK  task         : $TaskName (every $IntervalMinutes min, runs while you are logged on)"
Write-Output "OK  key          : $key"
Write-Output ""
Write-Output "Add this ONE line to .76 C:\ProgramData\ssh\administrators_authorized_keys :"
Write-Output "restrict,$receiver $public"
