"""End-to-end worldbuilding recipe verification against the live server.

Creates a fresh portable-mode workspace through /api/crews/recipe, starts the
worldbuilding crew with one click, waits for completion, and verifies the
principal canon and graph artifacts on disk. This intentionally tests input and
output only; worker internals are covered by unit/integration tests.

Usage: python e2e_worldbuilding.py [model] [base_url]
Exit code 0 = pass, 1 = fail.
"""

import asyncio
import os
import sys
import time
from pathlib import Path

import httpx

BASE = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8788"
MODEL = sys.argv[1] if len(sys.argv) > 1 else "mimo-v2.6:9b"
TIMEOUT = int(os.environ.get("E2E_WORLDBUILDING_TIMEOUT", "2400"))

EXPECTED = [
    "Index.md",
    "Canon/01 - World Foundation.md",
    "Canon/02 - Cosmology and Geography.md",
    "Canon/03 - Peoples, Cultures and Institutions.md",
    "Canon/04 - History and Timeline.md",
    "Canon/05 - Systems, Economy and Conflicts.md",
    "Canon/Consistency Review.md",
    "Canon/Entity Register.md",
    "Canon/Graph Handoff.md",
    "World Bible.md",
    "Graph/entities.md",
    "Graph/relationships.md",
    "Graph/history.md",
    "Graph/bibliography.md",
    "Graph/Validation Report.md",
]


async def main() -> int:
    root = Path(__file__).parent / "workspaces" / f"e2e-worldbuilding-{int(time.time())}"
    root.mkdir(parents=True, exist_ok=True)
    target = root / "Worldbuilding" / "E2E Tiny Realm"
    payload = {
        "recipe": "worldbuilding",
        "workspace": str(root),
        "target_folder": "Worldbuilding/E2E Tiny Realm",
        "work_title": "E2E Tiny Realm",
        "worldbuilding_objective": (
            "Create a compact original fantasy realm for verification: one isolated city, "
            "one unusual physical law, one faction, one historical turning point, and one "
            "power system. Keep the result coherent but small."
        ),
        "theme": "compact test fantasy",
        "model": MODEL,
        "run_graph_commands": False,
    }

    crew_id = None
    async with httpx.AsyncClient(base_url=BASE, timeout=30) as client:
        try:
            health = (await client.get("/api/health")).json()
        except httpx.HTTPError as e:
            print(f"FAIL: server not reachable: {e}")
            return 1
        if not health["ollama_ok"]:
            print("FAIL: ollama not reachable from server")
            return 1

        resp = await client.post("/api/crews/recipe", json=payload)
        if resp.status_code != 200:
            print(f"FAIL: create worldbuilding recipe: {resp.status_code} {resp.text}")
            return 1
        crew = resp.json()
        crew_id = crew["config"]["id"]
        keys = [step["key"] for step in crew["steps"]]
        print(f"worldbuilding crew created: {crew_id}; steps={len(keys)}; workspace={target}")
        if crew["config"]["metadata"].get("graph_mode") != "portable":
            print("FAIL: fresh workspace did not use portable graph mode")
            return 1

        resp = await client.post(f"/api/crews/{crew_id}/start")
        if resp.status_code != 200:
            print(f"FAIL: start crew: {resp.status_code} {resp.text}")
            return 1
        print("worldbuilding crew started with one Start click")

        deadline = time.time() + TIMEOUT
        last_line = ""
        status = "running"
        while time.time() < deadline:
            await asyncio.sleep(5)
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
            for ev in events[-24:]:
                print(f"  [{ev['kind']}] {(ev.get('text') or '')[:240]}")
            print("FAIL: worldbuilding crew did not complete")
            return 1

        missing = [path for path in EXPECTED if not (target / path).exists()]
        if missing:
            print(f"FAIL: missing worldbuilding artifacts {missing}")
            return 1

        bible = (target / "World Bible.md").read_text(encoding="utf-8", errors="replace")
        handoff = (target / "Canon/Graph Handoff.md").read_text(encoding="utf-8", errors="replace")
        entities = (target / "Graph/entities.md").read_text(encoding="utf-8", errors="replace")
        qa = (target / "Graph/Validation Report.md").read_text(encoding="utf-8", errors="replace")
        if "# E2E Tiny Realm World Bible" not in bible or "## Canon overview" not in bible:
            print("FAIL: World Bible lacks the expected title or canon overview")
            return 1
        if "## Entities" not in handoff or "## Relationships" not in handoff:
            print("FAIL: graph handoff lacks entity or relationship guidance")
            return 1
        if "## Entities" not in entities or "## Commands or checks" not in qa or "## Verdict" not in qa:
            print("FAIL: portable graph output lacks entity or QA sections")
            return 1

        await client.delete(f"/api/crews/{crew_id}")
        print("PASS: worldbuilding recipe produced canon documents and a portable knowledge graph")
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
