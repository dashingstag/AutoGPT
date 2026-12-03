# Stops the background Worker Studio server (the pythonw.exe running run.py).
$procs = Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe'" |
    Where-Object { $_.CommandLine -match '(^|[\\/\\s])run\.py' }

if (-not $procs) {
    Write-Host 'Worker Studio server is not running.'
    exit 0
}
foreach ($p in $procs) {
    Stop-Process -Id $p.ProcessId -Force
    Write-Host "stopped Worker Studio server (pid $($p.ProcessId))"
}
