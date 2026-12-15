"""Create and start a supplemental final-judgment crew for a completed novel run."""

from __future__ import annotations

import argparse
import json
import re
import urllib.request
from pathlib import Path


def post_json(url: str, body: dict):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def chapter_sort(path: Path) -> int:
    match = re.search(r"Chapter\s+(\d+)", path.name)
    return int(match.group(1)) if match else 999


def build_task(chapter_file: Path, number: int, target_score: int) -> tuple[str, str, str]:
    title = re.sub(r"^Chapter\s+\d+\s+-\s+", "", chapter_file.stem)
    original_review = f"Draft/Reviews/Chapter {number} - Council Review.md"
    verdict = f"Draft/Chapter {number} - Council Verdict.md"
    final_review = f"Draft/Reviews/Chapter {number} - Final Council Review.md"
    final_rel = f"Chapters/{chapter_file.name}"
    task = f"""
You are the Final Council Judge for Chapter {number}, `{title}`.

Read the finished manuscript `{final_rel}`, the original Council review `{original_review}`, and the revision verdict `{verdict}`. Judge the revised final manuscript honestly against the Council standards already applied in those documents. Do not edit the manuscript.

Write `{final_review}` with exactly these sections:
## Post-revision judgment
## Evidence
## Remaining risks
## Scores

In `## Post-revision judgment`, say whether revision resolved the original Council's fatal, structural, enhancement and polish directives.
In `## Evidence`, cite concrete manuscript strengths and remaining weaknesses rather than generic praise.
In `## Scores`, use exactly these lines with integer values from 0 to 100:
Mandate score: NN/100
Cultivation score: NN/100
Contest score: NN/100
Overall score: NN/100

Reserve scores above {target_score} for revised work that is genuinely excellent: scene-level causality, intelligent opposition, clear power cost, emotional consequence, readable prose and a strong exit hook. Do not inflate the score merely because revision occurred. Verify the file before finishing.
""".strip()
    return task, final_review, final_rel


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8788/")
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--novel-root", default=r"C:\Workspace\Novel")
    parser.add_argument("--model", default="mimo-v2.6:9b")
    parser.add_argument("--target-score", type=int, default=90)
    parser.add_argument("--max-concurrency", type=int, default=3)
    args = parser.parse_args()

    workdir = Path(args.workdir).resolve()
    finals = sorted((workdir / "Chapters").glob("Chapter *.md"), key=chapter_sort)
    if len(finals) < 10:
        raise SystemExit(f"expected at least 10 final chapters, found {len(finals)}")

    steps = []
    for path in finals[:10]:
        number = chapter_sort(path)
        task, final_review, final_rel = build_task(path, number, args.target_score)
        original_review = f"Draft/Reviews/Chapter {number} - Council Review.md"
        verdict = f"Draft/Chapter {number} - Council Verdict.md"
        steps.append(
            {
                "key": f"final_score_{number:02d}",
                "name": f"Chapter {number} final judge",
                "depends_on": [],
                "worker": {
                    "name": f"Final Council Judge {number}",
                    "model": args.model,
                    "task": task,
                    "max_iterations": 35,
                    "temperature": 0.25,
                    "thinking": False,
                    "tool_mode": "auto",
                    "allow_shell": False,
                    "allow_web": False,
                    "allow_ask_user": False,
                    "deliverables": [
                        {
                            "path": final_review,
                            "min_bytes": 600,
                            "must_contain": [
                                "Mandate score:",
                                "Cultivation score:",
                                "Contest score:",
                                "Overall score:",
                            ],
                        }
                    ],
                    "read_only_roots": [str(Path(args.novel_root).resolve())],
                    "required_reads": [final_rel, original_review, verdict],
                    "context_tokens": 16384,
                },
            }
        )

    body = {
        "name": f"Final Council scoring — {workdir.name}",
        "workspace": str(workdir),
        "max_concurrency": args.max_concurrency,
        "steps": steps,
    }
    base = args.url.rstrip("/")
    created = post_json(base + "/api/crews", body)
    crew_id = created["config"]["id"]
    post_json(base + f"/api/crews/{crew_id}/start", {})
    print(json.dumps({"crew_id": crew_id, "status": "running", "steps": len(steps)}))


if __name__ == "__main__":
    main()
