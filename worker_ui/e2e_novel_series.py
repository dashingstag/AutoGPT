"""Drive the real Worker Studio UI in a headless browser and start a novel crew.

The visible Worker Studio browser window remains the only user-facing browser
window; Edge is launched headless here solely so the same DOM buttons/inputs a
user would use are exercised programmatically.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import tempfile
import time
from pathlib import Path

import urllib.request

import websockets

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"


class CDP:
    def __init__(self, websocket_url: str):
        self.websocket_url = websocket_url
        self.ws = None
        self.next_id = 0
        self.pending = {}
        self.reader = None

    async def connect(self):
        self.ws = await websockets.connect(self.websocket_url, max_size=20_000_000)
        self.reader = asyncio.create_task(self._read())

    async def close(self):
        if self.reader:
            self.reader.cancel()
        if self.ws:
            await self.ws.close()

    async def _read(self):
        while True:
            message = json.loads(await self.ws.recv())
            if "id" in message and message["id"] in self.pending:
                self.pending.pop(message["id"]).set_result(message)

    async def command(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        ident = self.next_id
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.pending[ident] = future
        await self.ws.send(json.dumps({"id": ident, "method": method, "params": params or {}}))
        message = await future
        if "error" in message:
            raise RuntimeError(f"CDP {method}: {message['error']}")
        return message.get("result", {})

    async def eval(self, expression: str):
        result = await self.command(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True},
        )
        if "exceptionDetails" in result:
            raise RuntimeError(f"browser JS exception: {result['exceptionDetails']}")
        return result.get("result", {}).get("value")


def get_json(url: str, timeout: float = 1.0):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def browser_executable() -> str:
    for path in (EDGE, CHROME):
        if Path(path).exists():
            return path
    raise RuntimeError("neither Edge nor Chrome was found")


def wait_for_cdp(port: int, timeout: float = 10) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            targets = get_json(f"http://127.0.0.1:{port}/json/list", timeout=0.5)
            for target in targets:
                if target.get("type") == "page" and "127.0.0.1:8788" in target.get("url", ""):
                    return target["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.2)
    raise RuntimeError("headless browser CDP target did not appear")


async def wait_js(cdp: CDP, predicate: str, timeout: float = 10, label: str = "condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if await cdp.eval(predicate):
            return
        await asyncio.sleep(0.2)
    raise RuntimeError(f"timed out waiting for {label}")


async def drive_ui(args) -> str:
    port = args.cdp_port
    with tempfile.TemporaryDirectory(prefix="worker-studio-ui-", ignore_cleanup_errors=True) as profile:
        command = [
            browser_executable(),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile}",
            args.url,
        ]
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cdp = None
        try:
            cdp = CDP(wait_for_cdp(port))
            await cdp.connect()
            await wait_js(cdp, "!!document.getElementById('btn-new-crew')", label="Worker Studio UI")
            await wait_js(
                cdp,
                "typeof state !== 'undefined' && state.models.some((m) => m.name === " + json.dumps(args.model) + ")",
                timeout=12,
                label="Ollama model list in the UI",
            )
            await cdp.eval("document.getElementById('btn-new-crew').click(); 'opened'")
            await wait_js(cdp, "!document.getElementById('crew-modal-overlay').hidden", label="crew modal")
            await cdp.eval("fillCrewModelSelects(); 'models-refreshed'")

            values = {
                "c-workspace": args.workspace,
                "c-project": args.project,
                "c-work-title": args.work_title,
                "c-entry-title": args.entry_title,
                "c-form": "chapter",
                "c-number": str(args.entry_number),
                "c-chapter-count": str(args.chapter_count),
                "c-premise": args.premise,
                "c-draft-min": str(args.draft_min_chars),
                "c-target-score": str(args.target_score),
            }
            script = """
              (() => {
                const values = %s;
                for (const [id, value] of Object.entries(values)) {
                  const input = document.getElementById(id);
                  if (!input) throw new Error('missing input ' + id);
                  input.value = value;
                  input.dispatchEvent(new Event('input', {bubbles: true}));
                  input.dispatchEvent(new Event('change', {bubbles: true}));
                }
                for (const id of ['c-model-architect','c-model-writer','c-model-council','c-model-editor','c-model-continuity']) {
                  const select = document.getElementById(id);
                  select.value = %s;
                  if (select.value !== %s) throw new Error('model option unavailable for ' + id + ': ' + select.value);
                  select.dispatchEvent(new Event('change', {bubbles: true}));
                }
                document.getElementById('c-overwrite').checked = false;
                return 'filled';
              })();
            """ % (json.dumps(values), json.dumps(args.model), json.dumps(args.model))
            await cdp.eval(script)
            await cdp.eval("document.getElementById('btn-save-crew').click(); 'save-clicked'")

            deadline = time.time() + 15
            crew = None
            while time.time() < deadline:
                crews = get_json(args.url.rstrip("/") + "/api/crews", timeout=1)
                crew = next(
                    (c for c in crews if c["config"]["metadata"].get("work_title") == args.work_title),
                    None,
                )
                if crew:
                    break
                await asyncio.sleep(0.3)
            if not crew:
                raise RuntimeError("crew did not appear after clicking the UI save button")

            await wait_js(
                cdp,
                "typeof state !== 'undefined' && state.selectedCrewId === " + json.dumps(crew["config"]["id"]),
                timeout=8,
                label="newly created crew selection in the UI",
            )
            await wait_js(
                cdp,
                "!document.getElementById('btn-crew-start').hidden",
                timeout=8,
                label="crew detail start button",
            )
            entered = ""
            for _attempt in range(5):
                await cdp.eval("document.getElementById('btn-crew-start').click(); 'start-clicked'")
                deadline = time.time() + 4
                while time.time() < deadline:
                    state = get_json(
                        args.url.rstrip("/") + "/api/crews/" + crew["config"]["id"], timeout=1
                    )
                    entered = state["config"]["status"]
                    if entered in {"running", "done"}:
                        return crew["config"]["id"]
                    await asyncio.sleep(0.3)
                await asyncio.sleep(0.5)
            raise RuntimeError(f"crew did not enter running state after UI start clicks: {entered}")
        finally:
            if cdp:
                await cdp.close()
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
            if subprocess.os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8788/")
    parser.add_argument("--workspace", default=r"C:\Workspace\Novel")
    parser.add_argument("--project", default="Story of Cycles")
    parser.add_argument("--work-title", required=True)
    parser.add_argument("--entry-title", required=True)
    parser.add_argument("--premise", required=True)
    parser.add_argument("--model", default="mimo-v2.6:9b")
    parser.add_argument("--entry-number", type=int, default=1)
    parser.add_argument("--chapter-count", type=int, default=10)
    parser.add_argument("--draft-min-chars", type=int, default=2500)
    parser.add_argument("--target-score", type=int, default=90)
    parser.add_argument("--cdp-port", type=int, default=9223)
    args = parser.parse_args()
    crew_id = asyncio.run(drive_ui(args))
    print(json.dumps({"crew_id": crew_id, "status": "running", "work_title": args.work_title}))


if __name__ == "__main__":
    main()
