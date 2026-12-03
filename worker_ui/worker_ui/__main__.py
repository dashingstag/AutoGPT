"""Entry point: python -m worker_ui [--port 8788] [--host 127.0.0.1]"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from .server import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Worker Studio server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--ollama", default="http://localhost:11434")
    parser.add_argument("--no-browser", action="store_true")
    root = Path(__file__).parent.parent
    parser.add_argument("--data-dir", default=str(root / "data"))
    parser.add_argument("--workspaces", default=str(root / "workspaces"))
    args = parser.parse_args()

    app = create_app(
        data_dir=Path(args.data_dir),
        workspaces_root=Path(args.workspaces),
        ollama_url=args.ollama,
    )

    url = f"http://{args.host}:{args.port}"
    if not args.no_browser:
        def open_browser() -> None:
            time.sleep(1.2)
            webbrowser.open(url)

        threading.Thread(target=open_browser, daemon=True).start()

    print(f"Worker Studio running at {url}")

    # single-instance guard: a second server for the same port exits immediately
    # instead of hanging on a failed bind (Windows pythonw makes that a silent zombie)
    if os.name == "nt":
        import ctypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        mutex_name = f"Local\\WorkerStudioServer-{args.host}-{args.port}"
        handle = k32.CreateMutexW(None, True, mutex_name)
        if handle and ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            # os._exit: skip interpreter shutdown — it is not needed before
            # uvicorn starts and avoids any hang in pythonw's null-handle cleanup
            os._exit(0)
        # `handle` is intentionally never released — the kernel reclaims it on exit

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
