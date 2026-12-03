"""Server-side directory browsing for the workspace picker.

Worker Studio runs on the user's own machine with the user's own
privileges, so this is plain path-based listing — the safety model is the
user's own account, same as any file manager. Directories only (it is a
folder picker); Windows drive roots are enumerated when no path is given.
"""

from __future__ import annotations

import os
import string
import sys
from pathlib import Path

from pydantic import BaseModel

MAX_ENTRIES = 500

# per-volume system noise never worth picking through
_SKIP_ANYWHERE = {"$recycle.bin", "system volume information", "found.000"}
# windows' own folders at a drive's top level
_SKIP_AT_DRIVE_TOP = {
    "documents and settings",
    "program files",
    "program files (x86)",
    "programdata",
    "recovery",
    "windows",
}


class DirEntry(BaseModel):
    name: str
    path: str


class BrowseResult(BaseModel):
    path: str  # normalized current path, "" for the roots view
    parent: str | None  # normalized parent path, "" means "up to roots", None means nowhere
    is_root_level: bool  # true when showing the list of drives/roots
    entries: list[DirEntry]
    error: str = ""


def list_roots() -> list[DirEntry]:
    if sys.platform == "win32":
        roots = []
        for letter in string.ascii_uppercase:
            drive = f"{letter}:{os.sep}"
            if os.path.exists(drive):
                roots.append(DirEntry(name=drive, path=drive))
        return roots
    return [DirEntry(name="/", path="/")]


def _normalize(path: str) -> str:
    return os.path.normpath(path.strip())


def browse(path: str | None) -> BrowseResult:
    """List the subdirectories of `path` (or the drive roots when empty)."""
    if not path or not path.strip():
        return BrowseResult(
            path="",
            parent=None,
            is_root_level=True,
            entries=list_roots(),
        )

    norm = _normalize(path)
    p = Path(norm)
    if not p.exists():
        return BrowseResult(path=norm, parent=_parent_of(p), is_root_level=False, entries=[], error="folder does not exist")
    if not p.is_dir():
        return BrowseResult(path=norm, parent=_parent_of(p), is_root_level=False, entries=[], error="not a folder")

    parent = _parent_of(p)
    at_drive_top = len(p.parts) <= 1 or str(p.parent) == str(p)
    entries: list[DirEntry] = []
    error = ""
    try:
        children = sorted(p.iterdir(), key=lambda c: c.name.lower())
    except PermissionError:
        return BrowseResult(path=norm, parent=parent, is_root_level=False, entries=[], error="access denied")
    except OSError as e:
        return BrowseResult(path=norm, parent=parent, is_root_level=False, entries=[], error=str(e))

    for child in children:
        if len(entries) >= MAX_ENTRIES:
            break
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        lowered = child.name.lower()
        if lowered in _SKIP_ANYWHERE:
            continue
        if at_drive_top and lowered in _SKIP_AT_DRIVE_TOP:
            continue
        entries.append(DirEntry(name=child.name, path=str(child)))
    return BrowseResult(path=norm, parent=parent, is_root_level=False, entries=entries, error=error)


def _parent_of(p: Path) -> str | None:
    parent = p.parent
    if str(parent) == str(p):
        # already at a filesystem root — on Windows the next level up is the drive list
        return "" if sys.platform == "win32" else None
    return str(parent)


def make_dir(path: str) -> str:
    """Create a directory (and parents). Returns the normalized path."""
    if not path or not path.strip():
        raise ValueError("empty path")
    norm = _normalize(path)
    os.makedirs(norm, exist_ok=True)
    return norm
