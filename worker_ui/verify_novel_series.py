"""Wait for and verify a confined multi-chapter Novel crew run."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
import urllib.request
from pathlib import Path

from worker_ui.scoring import build_scorecard

PROHIBITED_FINAL_HEADINGS = [
    "## Battle design notes",
    "## Scores",
    "## Tribunal estimate",
    "## Revision decisions",
    "## Structural directives",
]
META_PATTERNS = [
    r"(?i)\bas an ai\b",
    r"(?i)\bthis chapter\b.{0,80}\b(will|would|should)\b",
    r"(?i)\boutline\b",
    r"(?i)\bsynopsis\b",
]


def get_json(url: str, timeout: float = 2.0):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def paragraph_count(text: str) -> int:
    return sum(1 for part in re.split(r"\n\s*\n", text) if len(part.strip()) >= 40)


def scan_outside_writes(root: Path, work_dir: Path, since: float) -> list[str]:
    outside = []
    root = root.resolve()
    work_dir = work_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in {".git", ".hg", ".svn"}]
        current = Path(dirpath).resolve()
        if current == work_dir or work_dir in current.parents:
            dirnames[:] = []
            continue
        for filename in filenames:
            path = current / filename
            try:
                if path.stat().st_mtime >= since - 1:
                    outside.append(str(path))
            except OSError:
                pass
    return sorted(outside)


def verify(args) -> dict:
    crew_id = args.crew_id
    base = args.url.rstrip("/")
    crew = get_json(f"{base}/api/crews/{crew_id}")
    cfg = crew["config"]
    work_dir = Path(cfg["workspace"]).resolve()
    novel_root = Path(args.novel_root).resolve()
    expected = int(cfg["metadata"].get("chapter_count", args.expected_chapters))
    target = int(cfg["metadata"].get("target_score", args.target_score))

    chapter_files = sorted((work_dir / "Chapters").glob("Chapter *.md")) if (work_dir / "Chapters").exists() else []
    numbered = {}
    for path in chapter_files:
        match = re.search(r"Chapter\s+(\d+)\b", path.name)
        if match:
            numbered[int(match.group(1))] = path
    missing_chapters = [n for n in range(1, expected + 1) if n not in numbered]

    file_reports = []
    failures = []
    warnings = []
    hashes = {}
    protagonist_hits = 0
    for n in range(1, expected + 1):
        path = numbered.get(n)
        if not path:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        hashes.setdefault(digest, []).append(path.name)
        issues = []
        if len(text) < args.min_final_chars:
            issues.append(f"too short: {len(text)} chars")
        count = paragraph_count(text)
        if count < args.min_paragraphs:
            issues.append(f"too few substantial paragraphs: {count}")
        for heading in PROHIBITED_FINAL_HEADINGS:
            if heading in text:
                issues.append(f"contains meta heading {heading!r}")
        for pattern in META_PATTERNS:
            if re.search(pattern, text):
                issues.append(f"contains meta/outline pattern {pattern!r}")
        protagonist = len(re.findall(r"\bShen(?:\s+Lian)?\b", text, flags=re.I))
        if protagonist:
            protagonist_hits += 1
        else:
            warnings.append(f"chapter {n}: protagonist name Shen not found")
        if text.rstrip() and text.rstrip()[-1] not in '.!?”\’)':
            warnings.append(f"chapter {n}: final character does not look like completed punctuation")
        file_reports.append(
            {
                "chapter": n,
                "path": str(path),
                "chars": len(text),
                "paragraphs": count,
                "protagonist_mentions": protagonist,
                "issues": issues,
            }
        )
        failures.extend(f"chapter {n}: {issue}" for issue in issues)

    for duplicate in hashes.values():
        if len(duplicate) > 1:
            failures.append("duplicate final chapter content: " + ", ".join(duplicate))
    if len(chapter_files) != expected:
        failures.append(f"expected {expected} final markdown files, found {len(chapter_files)}")
    if missing_chapters:
        failures.append("missing numbered chapters: " + ", ".join(map(str, missing_chapters)))
    if protagonist_hits < max(1, int(expected * 0.8)):
        failures.append(f"protagonist continuity weak: Shen appears in {protagonist_hits}/{expected} chapters")

    scorecard = build_scorecard(work_dir, target)
    final_reviews = []
    review_dir = work_dir / "Draft" / "Reviews"
    if review_dir.exists():
        final_reviews = sorted(review_dir.glob("Chapter * - Final Council Review.md"))
    if len(final_reviews) != expected:
        failures.append(f"expected {expected} final post-revision council reviews, found {len(final_reviews)}")
    if scorecard["review_count"] != expected:
        failures.append(f"expected {expected} scored council reviews, found {scorecard['review_count']}")
    if scorecard["missing_scores"]:
        failures.append("reviews missing explicit overall scores: " + ", ".join(scorecard["missing_scores"]))
    if not scorecard["average"] > target:
        failures.append(f"council average {scorecard['average']} is not above {target}")

    workers = get_json(f"{base}/api/workers")
    members = [w for w in workers if w["config"].get("crew_id") == crew_id]
    if len(members) != len(crew["steps"]):
        failures.append(f"expected {len(crew['steps'])} crew workers, found {len(members)}")
    bad_workspaces = [w["config"]["name"] for w in members if Path(w["config"]["workspace"]).resolve() != work_dir]
    if bad_workspaces:
        failures.append("workers with incorrect writable workspace: " + ", ".join(bad_workspaces[:8]))
    bad_roots = [
        w["config"]["name"]
        for w in members
        if [str(Path(p).resolve()) for p in w["config"].get("read_only_roots", [])] != [str(novel_root)]
    ]
    if bad_roots:
        failures.append("workers missing Novel read-only reference root: " + ", ".join(bad_roots[:8]))

    since = float(cfg.get("created_at") or time.time())
    outside_writes = scan_outside_writes(novel_root, work_dir, since)
    if outside_writes:
        failures.append("files modified outside confined work folder: " + ", ".join(outside_writes[:12]))

    steps_failed = [s["key"] for s in crew["steps"] if s["status"] in {"error", "stopped"}]
    if steps_failed:
        failures.append("failed crew steps: " + ", ".join(steps_failed))
    if cfg["status"] != "done":
        failures.append(f"crew status is {cfg['status']}, not done")

    return {
        "pass": not failures,
        "crew_id": crew_id,
        "crew_status": cfg["status"],
        "work_dir": str(work_dir),
        "expected_chapters": expected,
        "chapter_files": file_reports,
        "council_average": scorecard["average"],
        "council_review_count": scorecard["review_count"],
        "scorecard_passes": scorecard["passes"],
        "outside_write_count": len(outside_writes),
        "outside_writes": outside_writes,
        "worker_count": len(members),
        "failures": failures,
        "warnings": warnings,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("crew_id")
    parser.add_argument("--url", default="http://127.0.0.1:8788/")
    parser.add_argument("--novel-root", default=r"C:\Workspace\Novel")
    parser.add_argument("--expected-chapters", type=int, default=10)
    parser.add_argument("--target-score", type=int, default=90)
    parser.add_argument("--min-final-chars", type=int, default=1800)
    parser.add_argument("--min-paragraphs", type=int, default=6)
    parser.add_argument("--timeout", type=int, default=7200)
    parser.add_argument("--no-wait", action="store_true")
    args = parser.parse_args()

    base = args.url.rstrip("/")
    deadline = time.time() + args.timeout
    if not args.no_wait:
        while time.time() < deadline:
            crew = get_json(f"{base}/api/crews/{args.crew_id}")
            status = crew["config"]["status"]
            counts = {}
            for step in crew["steps"]:
                counts[step["status"]] = counts.get(step["status"], 0) + 1
            print(f"crew {status}; steps {counts}", flush=True)
            if status in {"done", "error", "stopped"}:
                break
            time.sleep(30)
    report = verify(args)
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["pass"] else 1)


if __name__ == "__main__":
    main()
