"""E2E test for the ask_user interactive flow: worker must pause, wait for
a human answer, then use it. Exit 0 = pass."""

import asyncio
import sys
import time

import httpx

BASE = "http://127.0.0.1:8788"
MODEL = sys.argv[1] if len(sys.argv) > 1 else "mimo-v2.6:9b"
TIMEOUT = 300

TASK = (
    "First, use the ask_user tool to ask which color the user wants. "
    "Wait for their answer. Then write a file color.txt containing only the color "
    "they answered. Then finish."
)


async def main() -> int:
    async with httpx.AsyncClient(base_url=BASE, timeout=30) as client:
        resp = await client.post(
            "/api/workers",
            json={
                "name": "E2E Ask",
                "model": MODEL,
                "task": TASK,
                "max_iterations": 20,
                "allow_ask_user": True,
            },
        )
        if resp.status_code != 200:
            print(f"FAIL: create: {resp.text}")
            return 1
        wid = resp.json()["config"]["id"]
        await client.post(f"/api/workers/{wid}/start")
        print(f"worker {wid} started, waiting for it to ask…")

        deadline = time.time() + TIMEOUT
        answered = False
        status = "running"
        while time.time() < deadline:
            await asyncio.sleep(3)
            info = (await client.get(f"/api/workers/{wid}")).json()
            status = info["status"]
            if status == "waiting_input" and not answered:
                print(f"worker is asking: {info['pending_question']!r} — answering 'purple'")
                r = await client.post(f"/api/workers/{wid}/answer", json={"text": "purple"})
                if r.status_code != 200:
                    print(f"FAIL: answer rejected: {r.text}")
                    return 1
                answered = True
            if status in ("done", "error", "stopped"):
                break

        if not answered:
            print(f"FAIL: worker never asked (status={status})")
            events = (await client.get(f"/api/workers/{wid}/events")).json()
            for ev in events[-10:]:
                print(f"  [{ev['kind']}] {ev.get('tool','')} {(ev.get('text') or ev.get('result') or '')[:150]}")
            return 1
        if status != "done":
            print(f"FAIL: final status {status}")
            return 1

        files = (await client.get(f"/api/workers/{wid}/files")).json()["files"]
        paths = {f["path"].replace("\\", "/") for f in files if not f["dir"]}
        if "color.txt" not in paths:
            print(f"FAIL: color.txt missing, files: {paths}")
            return 1
        content = (
            await client.get(f"/api/workers/{wid}/file", params={"path": "color.txt"})
        ).json()["content"]
        if "purple" not in content.lower():
            print(f"FAIL: color.txt does not contain the answer 'purple': {content!r}")
            return 1

        await client.delete(f"/api/workers/{wid}")
        print("PASS: ask_user roundtrip — worker asked, waited, used the answer")
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
