# Creates "Worker Studio" shortcuts on the Desktop and in the Start Menu.
# The shortcut runs the launcher with pythonw.exe (no console window).
# Re-run this if you move the repo. Then right-click either shortcut and
# choose "Pin to taskbar" (on Windows 11: right-click -> Show more options).
$ErrorActionPreference = 'Stop'

$root      = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonw   = Join-Path (Split-Path -Parent $root) '.venv-workerui\Scripts\pythonw.exe'
$launcher  = Join-Path $root 'launcher.py'
$icon      = Join-Path $root 'assets\worker-studio.ico'

if (-not (Test-Path $pythonw))  { throw "pythonw.exe not found at $pythonw" }
if (-not (Test-Path $launcher)) { throw "launcher.py not found at $launcher" }
if (-not (Test-Path $icon))     { throw "icon not found at $icon - run tools/make_icon.py first" }

$ws = New-Object -ComObject WScript.Shell
$locations = @(
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Worker Studio.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'Worker Studio.lnk')
)

foreach ($lnk in $locations) {
    $sc = $ws.CreateShortcut($lnk)
    $sc.TargetPath       = $pythonw
    $sc.Arguments        = "`"$launcher`""
    $sc.WorkingDirectory = $root
    $sc.IconLocation     = $icon
    $sc.Description      = 'Worker Studio - autonomous workers on your local models'
    $sc.WindowStyle      = 7
    $sc.Save()
    Write-Host "created $lnk"
}

Write-Host ''
Write-Host 'To pin to the taskbar: right-click the Desktop shortcut -> Pin to taskbar'
Write-Host '(Windows 11: right-click -> Show more options -> Pin to taskbar)'
