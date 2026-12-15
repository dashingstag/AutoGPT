"""Create the Story Crew role models in Ollama.

Each story-* model is a thin customization layer over a base model (no extra
disk usage — layers are shared by digest):

  story-architect   bonsai-2:27b        plotting / outlines / structure
  story-writer      gemma4:12b-it-qat   scene-level prose drafts
  story-council     bonsai-2:27b        Council review personas
  story-editor      bonsai-2:27b        directive-driven revision
  story-continuity  bonsai-2:27b        canon consistency auditing

Run:  python modelfiles/create_models.py
Requires the base models to be pulled first (ollama pull bonsai-2:27b etc).
"""

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent


def main() -> int:
    files = sorted(HERE.glob("*.modelfile"))
    if not files:
        print("no .modelfile files found")
        return 1
    rc = 0
    for f in files:
        name = f.stem
        print(f"creating {name} ...", flush=True)
        r = subprocess.run(
            ["ollama", "create", name, "-f", str(f)],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            print(f"  FAILED: {r.stderr.strip() or r.stdout.strip()}")
            rc = 1
        else:
            print("  ok")
    return rc


if __name__ == "__main__":
    sys.exit(main())
