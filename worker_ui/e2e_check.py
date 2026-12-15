"""End-to-end verification: create a real worker on a real Ollama model,
run it against the live server, and check it produces the expected files.

Usage: python e2e_check.py [model]   (default mimo-v2.6:9b)
Exit code 0 = pass, 1 = fail.
"""

import asyncio
import sys
import time

import httpx

BASE = "http://127.0.0.1:8788"
MODEL = sys.argv[1] if len(sys.argv) > 1 else "mimo-v2.6:9b"
TIMEOUT = 420

TASK = (
    "Do these steps, in order: "
    "1) Create a file notes.txt containing exactly three short bullet points about coffee. "
    "2) Write a file summary/readme.md containing a markdown heading '# Coffee Notes' "
    "followed by one sentence describing what notes.txt contains. "
    "3) Read notes.txt back to verify it exists. "
    "Then finish."
)


async def main() -> int:
    async with httpx.AsyncClient(base_url=BASE, timeout=30) as client:
        # health
        try:
            h = (await client.get("/api/health")).json()
        except httpx.HTTPError as e:
            print(f"FAIL: server not reachable: {e}")
            return 1
        if not h["ollama_ok"]:
            print("FAIL: ollama not reachable from server")
            return 1
        print(f"server up, ollama ok, {h['model_count']} models")

        # create worker
        resp = await client.post(
            "/api/workers",
            json={
                "name": "E2E Check",
                "model": MODEL,
                "task": TASK,
                "max_iterations": 25,
                "thinking": False,
            },
        )
        if resp.status_code != 200:
            print(f"FAIL: create worker: {resp.status_code} {resp.text}")
            return 1
        wid = resp.json()["config"]["id"]
        print(f"worker created: {wid}")

        # start
        resp = await client.post(f"/api/workers/{wid}/start")
        if resp.status_code != 200:
            print(f"FAIL: start: {resp.status_code} {resp.text}")
            return 1
        print("worker started")

        # poll
        deadline = time.time() + TIMEOUT
        status = "running"
        last_iter = 0
        while time.time() < deadline:
            await asyncio.sleep(4)
            info = (await client.get(f"/api/workers/{wid}")).json()
            status = info["status"]
            if info["iteration"] != last_iter:
                last_iter = info["iteration"]
                print(f"  … status={status} iteration={last_iter}")
            if status in ("done", "error", "stopped"):
                break

        print(f"final status: {status}")
        if status != "done":
            events = (await client.get(f"/api/workers/{wid}/events")).json()
            print("--- last events ---")
            for ev in events[-15:]:
                text = (ev.get("text") or ev.get("result") or "")[:200]
                print(f"  [{ev['kind']}] {ev.get('tool','')} {text}")
            print(f"FAIL: worker did not finish (status={status})")
            return 1

        # verify files
        files = (await client.get(f"/api/workers/{wid}/files")).json()["files"]
        paths = {f["path"].replace("\\", "/") for f in files if not f["dir"]}
        print(f"workspace files: {sorted(paths)}")
        problems = []
        if "notes.txt" not in paths:
            problems.append("notes.txt missing")
        readme = next((p for p in paths if p.endswith("readme.md")), None)
        if readme is None:
            problems.append("summary/readme.md missing")
        else:
            content = (
                await client.get(f"/api/workers/{wid}/file", params={"path": readme})
            ).json()["content"]
            if "# Coffee Notes" not in content:
                problems.append("readme.md missing expected heading")
        if problems:
            print("FAIL: " + "; ".join(problems))
            return 1

        events = (await client.get(f"/api/workers/{wid}/events")).json()
        kinds = {e["kind"] for e in events}
        need = {"tool_call", "tool_result", "done"}
        missing = need - kinds
        if missing:
            print(f"FAIL: missing event kinds {missing}")
            return 1

        # cleanup the e2e worker so it doesn't clutter the UI
        await client.delete(f"/api/workers/{wid}")
        print("PASS: worker completed the task, files verified on disk, events complete")
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
