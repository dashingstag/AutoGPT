"""Worker Studio launcher — starts the server if needed and opens the UI.

Designed to be run with pythonw.exe (no console window) from the shortcuts
created by install-shortcut.ps1. Safe to run repeatedly: if the server is
already up it just opens the browser tab.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

URL = "http://127.0.0.1:8788"
ROOT = Path(__file__).resolve().parent
VENV_PYTHONW = ROOT.parent / ".venv-workerui" / "Scripts" / "pythonw.exe"
LOCK = ROOT / "data" / ".launch-lock"

# DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP — survive this launcher exiting
CREATIONFLAGS = 0x00000008 | 0x00000200

# a fresh lock means another launcher is already spawning the server
LOCK_STALE_AFTER = 60.0


def healthy() -> bool:
    try:
        with urllib.request.urlopen(URL + "/api/health", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def acquire_lock() -> bool:
    """True if we may spawn the server; False if another launcher is doing it.
    Atomic via O_EXCL; stale locks from crashed launchers are reclaimed."""
    try:
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        try:
            if time.time() - LOCK.stat().st_mtime > LOCK_STALE_AFTER:
                LOCK.unlink()
        except (OSError, FileNotFoundError):
            pass
        fd = os.open(str(LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
        return True
    except OSError:
        return False


def main() -> None:
    acquired = False
    if not healthy():
        acquired = acquire_lock()
        if acquired:
            py = VENV_PYTHONW if VENV_PYTHONW.exists() else Path(sys.executable)
            subprocess.Popen(
                [str(py), str(ROOT / "run.py"), "--no-browser"],
                cwd=str(ROOT),
                creationflags=CREATIONFLAGS,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        for _ in range(80):  # up to ~40s for first boot
            if healthy():
                break
            time.sleep(0.5)
    if acquired:
        try:
            LOCK.unlink()
        except OSError:
            pass
    webbrowser.open(URL)


if __name__ == "__main__":
    main()
