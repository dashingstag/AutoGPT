"""Deterministic extraction and reporting of Council numeric scores."""

from __future__ import annotations

import re
from pathlib import Path
from statistics import mean

OVERALL_SCORE_RE = re.compile(
    r"(?im)^\s*(?:#+\s*)?(?:\*\*)?overall\s+score\D{0,12}?(\d{1,3})\s*/\s*100\D{0,4}$"
)
CHAPTER_RE = re.compile(r"(?i)\bchapter\s+(\d+)\b")


def extract_overall_score(text: str) -> int | None:
    """Extract an explicit `Overall score: NN/100` line."""
    matches = [int(m.group(1)) for m in OVERALL_SCORE_RE.finditer(text)]
    if not matches:
        return None
    return max(0, min(100, matches[-1]))


def chapter_number_from_name(path: Path) -> int | None:
    match = CHAPTER_RE.search(path.name)
    return int(match.group(1)) if match else None


def build_scorecard(workspace: Path, target_score: int = 90) -> dict:
    """Read council review files under a confined work folder and aggregate scores."""
    root = Path(workspace)
    review_dir = root / "Draft" / "Reviews"
    reviews = []
    chapters: dict[int, list[int]] = {}
    missing_scores = []
    if review_dir.exists():
        candidates = []
        for path in sorted(review_dir.glob("*.md")):
            text = path.read_text(encoding="utf-8", errors="replace")
            score = extract_overall_score(text)
            rel = str(path.relative_to(root)).replace("\\", "/")
            chapter = chapter_number_from_name(path)
            candidates.append((path, rel, chapter, score, "final" in path.name.casefold()))
        # Prefer post-revision/final Council judgments when they exist. If a
        # chapter has several persona reviews at the selected stage, keep all of
        # them so the chapter average is the mean of the Council rather than an
        # arbitrary first review.
        grouped = {}
        for item in candidates:
            key = item[2] if item[2] is not None else item[1]
            grouped.setdefault(key, []).append(item)
        chosen_items = []
        for items in grouped.values():
            finals = [item for item in items if item[4]]
            chosen_items.extend(finals or items)
        for path, rel, chapter, score, _is_final in chosen_items:
            if score is None:
                missing_scores.append(rel)
                continue
            item = {"path": rel, "score": score, "chapter": chapter}
            reviews.append(item)
            if chapter is not None:
                chapters.setdefault(chapter, []).append(score)
    chapter_rows = [
        {
            "chapter": chapter,
            "average": round(mean(scores), 2),
            "count": len(scores),
        }
        for chapter, scores in sorted(chapters.items())
    ]
    all_scores = [item["score"] for item in reviews]
    average = round(mean(all_scores), 2) if all_scores else 0.0
    return {
        "workspace": str(root),
        "target_score": target_score,
        "review_count": len(reviews),
        "chapter_count": len(chapter_rows),
        "chapters": chapter_rows,
        "reviews": reviews,
        "missing_scores": missing_scores,
        "average": average,
        "passes": bool(all_scores) and average > target_score and not missing_scores,
    }


def render_scorecard(report: dict) -> str:
    lines = [
        "# Council Scorecard",
        "",
        f"Target average: above {report['target_score']}/100",
        f"Overall average: {report['average']}/100",
        f"Verdict: {'PASS' if report['passes'] else 'FAIL'}",
        "",
        "## Chapter averages",
    ]
    if report["chapters"]:
        for row in report["chapters"]:
            lines.append(
                f"- Chapter {row['chapter']}: {row['average']}/100 "
                f"from {row['count']} review(s)"
            )
    else:
        lines.append("- No scored chapters found")
    lines.extend(["", "## Review scores"])
    if report["reviews"]:
        for item in report["reviews"]:
            lines.append(f"- `{item['path']}`: {item['score']}/100")
    else:
        lines.append("- No explicit `Overall score: NN/100` lines found")
    if report["missing_scores"]:
        lines.extend(["", "## Reviews missing explicit overall scores"])
        for rel in report["missing_scores"]:
            lines.append(f"- `{rel}`")
    lines.append("")
    return "\n".join(lines)


def write_scorecard(workspace: Path, target_score: int = 90) -> dict:
    report = build_scorecard(workspace, target_score)
    path = Path(workspace) / "Draft" / "Council Scorecard.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_scorecard(report), encoding="utf-8")
    report["scorecard_path"] = str(path)
    return report
