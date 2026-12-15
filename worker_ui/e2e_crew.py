"""End-to-end crew verification against the live server and a real Ollama model.

Creates a small three-step dependency chain in a throwaway workspace:
planner -> writer -> reviewer. Verifies that one Start click coordinates the
workers and that every required markdown/text artifact exists on disk.

Usage: python e2e_crew.py [model]   (default mimo-v2.6:9b)
Exit code 0 = pass, 1 = fail.
"""

import asyncio
import sys
import time
from pathlib import Path

import httpx

BASE = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8788"
MODEL = sys.argv[1] if len(sys.argv) > 1 else "mimo-v2.6:9b"
TIMEOUT = 600


def worker(name, task, deliverable_path, min_bytes):
    return {
        "name": name,
        "model": MODEL,
        "task": task,
        "max_iterations": 16,
        "temperature": 0.2,
        "thinking": False,
        "deliverables": [{"path": deliverable_path, "min_bytes": min_bytes}],
    }


async def main() -> int:
    root = Path(__file__).parent / "workspaces" / f"e2e-crew-{int(time.time())}"
    root.mkdir(parents=True, exist_ok=True)
    payload = {
        "name": "E2E Coordinated Crew",
        "workspace": str(root),
        "steps": [
            {
                "key": "planner",
                "name": "Planner",
                "worker": worker(
                    "Planner",
                    "Write notes/premise.md containing exactly three concise bullet points for a tiny story about a fox, a bridge, and a debt. Then finish.",
                    "notes/premise.md",
                    60,
                ),
            },
            {
                "key": "writer",
                "name": "Writer",
                "depends_on": ["planner"],
                "worker": worker(
                    "Writer",
                    "Read notes/premise.md, then write draft/story.md as a markdown story of at least 180 characters with a heading and one complete paragraph. Then finish.",
                    "draft/story.md",
                    180,
                ),
            },
            {
                "key": "reviewer",
                "name": "Reviewer",
                "depends_on": ["writer"],
                "worker": worker(
                    "Reviewer",
                    "Read draft/story.md, then write review/verdict.md containing a markdown heading and exactly two bullet points: one strength and one revision suggestion. Then finish.",
                    "review/verdict.md",
                    60,
                ),
            },
        ],
    }

    async with httpx.AsyncClient(base_url=BASE, timeout=30) as client:
        try:
            health = (await client.get("/api/health")).json()
        except httpx.HTTPError as e:
            print(f"FAIL: server not reachable: {e}")
            return 1
        if not health["ollama_ok"]:
            print("FAIL: ollama not reachable from server")
            return 1

        resp = await client.post("/api/crews", json=payload)
        if resp.status_code != 200:
            print(f"FAIL: create crew: {resp.status_code} {resp.text}")
            return 1
        crew = resp.json()
        crew_id = crew["config"]["id"]
        print(f"crew created: {crew_id}; workspace={root}")

        resp = await client.post(f"/api/crews/{crew_id}/start")
        if resp.status_code != 200:
            print(f"FAIL: start crew: {resp.status_code} {resp.text}")
            return 1
        print("crew started with one Start click")

        deadline = time.time() + TIMEOUT
        last_line = ""
        status = "running"
        while time.time() < deadline:
            await asyncio.sleep(4)
            info = (await client.get(f"/api/crews/{crew_id}")).json()
            status = info["status"]
            steps = ", ".join(f"{s['key']}={s['status']}" for s in info["steps"])
            line = f"crew={status} | {steps}"
            if line != last_line:
                print("  … " + line)
                last_line = line
            if status in ("done", "error", "stopped"):
                break

        print(f"final crew status: {status}")
        if status != "done":
            events = (await client.get(f"/api/crews/{crew_id}/events")).json()
            print("--- crew events ---")
            for ev in events[-20:]:
                print(f"  [{ev['kind']}] {(ev.get('text') or '')[:240]}")
            print("FAIL: crew did not complete")
            return 1

        expected = ["notes/premise.md", "draft/story.md", "review/verdict.md"]
        missing = [p for p in expected if not (root / p).exists()]
        if missing:
            print(f"FAIL: missing files {missing}")
            return 1
        story = (root / "draft/story.md").read_text(encoding="utf-8", errors="replace")
        review = (root / "review/verdict.md").read_text(encoding="utf-8", errors="replace")
        if len(story) < 180 or "#" not in story:
            print("FAIL: story artifact is missing heading or too short")
            return 1
        if "#" not in review or "-" not in review:
            print("FAIL: review artifact does not look like markdown review")
            return 1

        await client.delete(f"/api/crews/{crew_id}")
        print("PASS: one click coordinated planner -> writer -> reviewer; artifacts verified on disk")
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
