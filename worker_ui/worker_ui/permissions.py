"""Workspace jailing and file-access permission checks.

Every file operation a worker performs is funnelled through WorkspaceJail,
which guarantees the resolved path stays inside the worker's workspace
directory (including through symlinks) and blocks access to sensitive
file names such as `.env` or private keys.
"""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path

SENSITIVE_PATTERNS = [
    ".env",
    ".env.*",
    "*.key",
    "*.pem",
    "*.p12",
    "*.pfx",
    "id_rsa*",
    "id_ed25519*",
    "*.keystore",
    "credentials.json",
    "secrets.json",
]


# VCS internal directories — never part of the workspace's meaningful file tree.
# Pruned from every listing (UI panel and worker list_folder alike), since a
# repo's .git contents are pure noise to both the user and the model.
VCS_NOISE_NAMES = frozenset({".git", ".svn", ".hg"})


def walk_workspace(root: Path):
    """Yield paths under `root` in deterministic order, pruning VCS internals.

    Does not follow symlinks (consistent with jail semantics). Both files and
    directories are yielded; entries named like noise dirs are skipped even
    when they are files (worktree `.git` pointer files).
    """
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in VCS_NOISE_NAMES)
        for d in dirnames:
            yield Path(dirpath) / d
        for f in sorted(filenames):
            if f not in VCS_NOISE_NAMES:
                yield Path(dirpath) / f


class JailError(PermissionError):
    pass


class SensitiveFileError(PermissionError):
    pass


def _normcase_str(p: Path) -> str:
    return os.path.normcase(str(p))


class WorkspaceJail:
    def __init__(self, root: Path, read_roots: list[Path] | None = None):
        self.root = Path(root).resolve()
        self._root_norm = _normcase_str(self.root)
        self.read_roots = []
        for root_path in read_roots or []:
            resolved = Path(root_path).resolve()
            if resolved == self.root:
                continue
            self.read_roots.append(resolved)
        self._read_root_norms = [_normcase_str(p) for p in self.read_roots]

    def resolve(self, rel: str, for_write: bool = False) -> Path:
        """Resolve a worker-supplied path inside the writable jail.

        Writes may only use the primary root. Reads may additionally use
        read-only reference roots. A relative read first prefers the primary
        workspace, then falls back to the first reference root containing it.
        """
        if not rel or rel.strip() == "":
            raise JailError("empty path")
        rel = rel.strip().replace("%20", " ")
        candidate = Path(rel)
        if candidate.is_absolute():
            resolved = Path(os.path.normpath(str(candidate)))
            try:
                resolved = resolved.resolve()
            except OSError:
                pass
            if self._inside(resolved):
                return resolved
            if not for_write and self._inside_read_root(resolved):
                return resolved
            raise JailError(
                f"path '{rel}' resolves outside the workspace — access denied"
            )

        resolved = (self.root / candidate).resolve()
        if not self._inside(resolved):
            raise JailError(
                f"path '{rel}' resolves outside the workspace — access denied"
            )
        if for_write or resolved.exists() or not self.read_roots:
            return resolved
        for read_root, read_norm in zip(self.read_roots, self._read_root_norms):
            reference = (read_root / candidate).resolve()
            ref_norm = _normcase_str(reference)
            if (
                (ref_norm == read_norm or ref_norm.startswith(read_norm + os.sep))
                and reference.exists()
            ):
                return reference
        return resolved

    def _inside(self, p: Path) -> bool:
        norm = _normcase_str(p)
        if norm == self._root_norm:
            return True
        return norm.startswith(self._root_norm + os.sep)

    def _inside_read_root(self, p: Path) -> bool:
        norm = _normcase_str(p)
        for root_norm in self._read_root_norms:
            if norm == root_norm or norm.startswith(root_norm + os.sep):
                return True
        return False

    def check_sensitive(self, p: Path) -> None:
        name = p.name.lower()
        for pattern in SENSITIVE_PATTERNS:
            if fnmatch.fnmatch(name, pattern.lower()):
                raise SensitiveFileError(
                    f"access to sensitive file '{p.name}' is denied"
                )

    def resolve_for_read(self, rel: str) -> Path:
        p = self.resolve(rel, for_write=False)
        self.check_sensitive(p)
        return p

    def resolve_for_write(self, rel: str) -> Path:
        p = self.resolve(rel, for_write=True)
        self.check_sensitive(p)
        return p

    def relative(self, p: Path) -> str:
        try:
            return str(p.relative_to(self.root))
        except ValueError:
            return str(p)
