"""Required-output validation for workers and crews."""

from __future__ import annotations

import json

from .permissions import WorkspaceJail
from .schemas import Deliverable

MAX_DELIVERABLE_READ = 1_000_000


def validate_deliverables(
    jail: WorkspaceJail, deliverables: list[Deliverable]
) -> list[str]:
    """Return human-readable problems for missing or inadequate files."""
    problems: list[str] = []
    for item in deliverables:
        label = item.path or "(empty path)"
        if not item.path.strip():
            problems.append("required deliverable has an empty path")
            continue
        try:
            path = jail.resolve_for_read(item.path)
        except PermissionError as e:
            problems.append(f"{label}: permission denied — {e}")
            continue
        if not path.exists():
            problems.append(f"{label}: file does not exist")
            continue
        if not path.is_file():
            problems.append(f"{label}: exists but is not a file")
            continue
        try:
            size = path.stat().st_size
        except OSError as e:
            problems.append(f"{label}: cannot stat file — {e}")
            continue
        required_size = max(1, item.min_bytes)
        if size < required_size:
            problems.append(
                f"{label}: too small ({size} bytes, need at least {required_size})"
            )
            continue
        if item.must_contain or item.must_not_contain or item.json_required:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                problems.append(f"{label}: cannot read file — {e}")
                continue
            if len(text) > MAX_DELIVERABLE_READ:
                text = text[:MAX_DELIVERABLE_READ]
            for needle in item.must_contain:
                if needle not in text:
                    problems.append(f"{label}: missing required text {needle!r}")
            for needle in item.must_not_contain:
                if needle in text:
                    problems.append(f"{label}: contains prohibited text {needle!r}")
            if item.json_required:
                try:
                    data = json.loads(text)
                except json.JSONDecodeError as e:
                    problems.append(f"{label}: invalid JSON — {e.msg}")
                    continue
                if not isinstance(data, dict):
                    problems.append(f"{label}: JSON root must be an object")
                    continue
                for key, expected in item.json_required.items():
                    actual = data.get(key)
                    if str(actual) != expected:
                        problems.append(
                            f"{label}: JSON key {key!r} must be {expected!r}, got {actual!r}"
                        )
        # valid deliverables produce no problem entry
    return problems


def describe_deliverables(deliverables: list[Deliverable]) -> str:
    lines = []
    for item in deliverables:
        requirements = [f"at least {max(1, item.min_bytes)} bytes"]
        if item.must_contain:
            requirements.append(
                "must contain: " + ", ".join(repr(x) for x in item.must_contain)
            )
        lines.append(f"- {item.path} ({'; '.join(requirements)})")
    return "\n".join(lines)
