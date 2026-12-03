"""Full verification of the taskbar launch path."""
import subprocess, sys, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).parent
LNK = r"C:\Users\dashi\OneDrive\Desktop\Worker Studio.lnk"

def healthy():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8788/api/health", timeout=1) as r:
            return r.status == 200
    except Exception:
        return False

def real_servers():
    """Count REAL interpreter processes (pythoncore child) running run.py."""
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'run\.py' -and $_.ExecutablePath -match 'pythoncore' } | Measure-Object | Select-Object -ExpandProperty Count"],
        capture_output=True, text=True)
    return int(out.stdout.strip() or 0)

def cleanup():
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "stop-worker-studio.ps1")], capture_output=True)
    subprocess.run(["powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'run\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"], capture_output=True)
    time.sleep(1.5)

results = []
cleanup()

# 1. launch via the actual desktop shortcut
t0 = time.time()
subprocess.run(["cmd", "/c", "start", "", LNK], capture_output=True)
up_at = None
while time.time() - t0 < 40:
    if healthy():
        up_at = time.time() - t0
        break
    time.sleep(0.5)
results.append(("shortcut launches server", up_at is not None, f"up in {up_at:.1f}s" if up_at else "never up"))
time.sleep(2)
n = real_servers()
results.append(("exactly one real server process", n == 1, f"count={n}"))

# 2. launch again while running — no duplicate
before = real_servers()
subprocess.run(["cmd", "/c", "start", "", LNK], capture_output=True)
time.sleep(5)
after = real_servers()
results.append(("relaunch while running adds no server", after == before, f"before={before} after={after}"))

# 3. simulate concurrent double-click race from cold
cleanup()
import threading
def click():
    subprocess.run([sys.executable, str(ROOT / "launcher.py")], capture_output=True)
threads = [threading.Thread(target=click) for _ in range(3)]
for t in threads: t.start()
for t in threads: t.join()
time.sleep(2)
n = real_servers()
results.append(("triple concurrent launch = one server", n == 1, f"count={n}"))
results.append(("healthy after race", healthy(), ""))

# 4. stop script kills everything
subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "stop-worker-studio.ps1")], capture_output=True)
time.sleep(2)
n = real_servers()
ok_down = not healthy()
results.append(("stop script kills all server processes", n == 0, f"count={n}"))
results.append(("health endpoint down after stop", ok_down, ""))

print()
fails = 0
for name, ok, detail in results:
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
    fails += 0 if ok else 1
print(f"\n{len(results)-fails}/{len(results)} checks passed")
