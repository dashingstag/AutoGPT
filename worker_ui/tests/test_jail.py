"""Path jail tests — the security boundary of the whole app."""

import os
from pathlib import Path

import pytest

from worker_ui.permissions import (
    JailError,
    SensitiveFileError,
    WorkspaceJail,
)


@pytest.fixture()
def jail(tmp_path: Path) -> WorkspaceJail:
    return WorkspaceJail(tmp_path / "ws")


def test_normal_relative_path(jail: WorkspaceJail):
    p = jail.resolve("notes/todo.txt")
    assert p.parent.name == "notes"


def test_dot_path_is_root(jail: WorkspaceJail):
    assert jail.resolve(".") == jail.root


def test_dotdot_escape_rejected(jail: WorkspaceJail):
    with pytest.raises(JailError):
        jail.resolve("../outside.txt")


def test_deep_dotdot_escape_rejected(jail: WorkspaceJail):
    with pytest.raises(JailError):
        jail.resolve("a/b/../../../../etc/passwd")


def test_absolute_path_outside_rejected(jail: WorkspaceJail):
    with pytest.raises(JailError):
        jail.resolve(str(Path(os.sep) / "tmp" / "definitely-not-in-ws-xyz" / "f.txt"))


def test_absolute_path_inside_allowed(jail: WorkspaceJail):
    inside = str(jail.root / "inner.txt")
    assert jail.resolve(inside) == jail.root / "inner.txt"


def test_empty_path_rejected(jail: WorkspaceJail):
    with pytest.raises(JailError):
        jail.resolve("   ")


def test_env_file_read_denied(jail: WorkspaceJail):
    with pytest.raises(SensitiveFileError):
        jail.resolve_for_read(".env")


def test_env_variant_denied(jail: WorkspaceJail):
    with pytest.raises(SensitiveFileError):
        jail.resolve_for_read("config/.env.production")


def test_key_file_denied(jail: WorkspaceJail):
    with pytest.raises(SensitiveFileError):
        jail.resolve_for_write("server.pem")


def test_normal_file_passes_sensitive_check(jail: WorkspaceJail):
    p = jail.resolve_for_read("notes/env-notes.txt")
    assert p.name == "env-notes.txt"


def test_symlink_escape_rejected(jail: WorkspaceJail, tmp_path: Path):
    outside = tmp_path / "secret-outside"
    outside.mkdir()
    ws = jail.root
    ws.mkdir(parents=True, exist_ok=True)
    link = ws / "evil-link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("cannot create symlinks on this system")
    with pytest.raises(JailError):
        jail.resolve("evil-link/pwned.txt")
