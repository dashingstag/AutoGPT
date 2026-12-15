"""E2E: worker pointed at a custom user-opened workspace folder (the
'open a workspace to work on' path). Verifies files land in THAT folder,
not the auto-created sandbox. Exit 0 = pass."""

import asyncio
import sys
import tempfile
import time
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8788"
MODEL = sys.argv[1] if len(sys.argv) > 1 else "mimo-v2.6:9b"
TIMEOUT = 300


async def main() -> int:
    # a real folder the user "opened" as a workspace, outside the app sandboxes
    ws_dir = Path(tempfile.mkdtemp(prefix="ws-open-test-"))
    (ws_dir / "seed.txt").write_text("seed content: alpha beta gamma\n", encoding="utf-8")
    print(f"custom workspace: {ws_dir}")

    async with httpx.AsyncClient(base_url=BASE, timeout=30) as client:
        resp = await client.post(
            "/api/workers",
            json={
                "name": "E2E Workspace",
                "model": MODEL,
                "task": (
                    "There is a file seed.txt in this workspace. Read it, then create "
                    "a file report.txt describing (in one line) what seed.txt contains. "
                    "Then finish."
                ),
                "workspace": str(ws_dir),
                "max_iterations": 20,
            },
        )
        if resp.status_code != 200:
            print(f"FAIL: create with custom workspace: {resp.status_code} {resp.text}")
            return 1
        wid = resp.json()["config"]["id"]
        print(f"worker created on custom workspace: {wid}")

        # sanity: files endpoint should already show seed.txt from the custom folder
        files = (await client.get(f"/api/workers/{wid}/files")).json()["files"]
        names = {f["path"].replace("\\", "/") for f in files}
        if "seed.txt" not in names:
            print(f"FAIL: files panel does not reflect custom workspace: {names}")
            return 1
        print("files panel correctly shows custom workspace contents")

        await client.post(f"/api/workers/{wid}/start")
        deadline = time.time() + TIMEOUT
        status = "running"
        while time.time() < deadline:
            await asyncio.sleep(4)
            info = (await client.get(f"/api/workers/{wid}")).json()
            status = info["status"]
            if status in ("done", "error", "stopped"):
                break

        if status != "done":
            print(f"FAIL: status={status}")
            events = (await client.get(f"/api/workers/{wid}/events")).json()
            for ev in events[-10:]:
                print(f"  [{ev['kind']}] {ev.get('tool','')} {(ev.get('text') or ev.get('result') or '')[:150]}")
            return 1

        # the crucial check: report.txt exists IN THE CUSTOM FOLDER on disk
        report = ws_dir / "report.txt"
        if not report.exists():
            print("FAIL: report.txt not written to the custom workspace folder")
            return 1
        content = report.read_text(encoding="utf-8", errors="replace")
        print(f"report.txt in custom workspace: {content.strip()[:100]!r}")

        # and NOT in the auto-sandbox location
        sandbox = Path(__file__).parent / "workspaces"
        leaked = list(sandbox.rglob("report.txt")) if sandbox.exists() else []
        leaked = [p for p in leaked if wid[:6] in str(p) or "e2e-workspace" in str(p).lower()]
        if leaked:
            print(f"FAIL: report.txt leaked into auto-sandbox: {leaked}")
            return 1

        await client.delete(f"/api/workers/{wid}")
        print("PASS: worker operated entirely inside the user-opened workspace")
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
