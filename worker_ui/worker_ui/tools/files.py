"""File tools, jailed to the worker's workspace. Always available."""

from __future__ import annotations

from typing import Any

from ..permissions import JailError, SensitiveFileError, VCS_NOISE_NAMES, walk_workspace
from . import Tool, ToolContext

MAX_READ_CHARS = 20000
MAX_WRITE_CHARS = 500_000
MAX_LIST_ENTRIES = 500


async def read_file(ctx: ToolContext, args: dict[str, Any]) -> str:
    path = ctx.jail.resolve_for_read(str(args.get("path", "")))
    if not path.exists():
        return f"ERROR: file does not exist: {args.get('path')}"
    if not path.is_file():
        return f"ERROR: not a file: {args.get('path')}"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return f"ERROR: could not read file: {e}"
    if len(text) > MAX_READ_CHARS:
        text = (
            text[:MAX_READ_CHARS]
            + f"\n\n[truncated — file is {len(text)} chars, showing first {MAX_READ_CHARS}]"
        )
    return text


async def write_file(ctx: ToolContext, args: dict[str, Any]) -> str:
    content = str(args.get("content", ""))
    if len(content) > MAX_WRITE_CHARS:
        return f"ERROR: content too large ({len(content)} chars, max {MAX_WRITE_CHARS})"
    path = ctx.jail.resolve_for_write(str(args.get("path", "")))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    except OSError as e:
        return f"ERROR: could not write file: {e}"
    return f"OK: wrote {len(content)} chars to {ctx.jail.relative(path)}"


async def edit_file(ctx: ToolContext, args: dict[str, Any]) -> str:
    path = ctx.jail.resolve_for_write(str(args.get("path", "")))
    if not path.exists():
        return f"ERROR: file does not exist: {args.get('path')}"
    old = str(args.get("old_text", ""))
    new = str(args.get("new_text", ""))
    if not old:
        return "ERROR: old_text must not be empty"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return f"ERROR: could not read file: {e}"
    count = text.count(old)
    if count == 0:
        return "ERROR: old_text not found in file — no change made"
    if count > 1:
        return f"ERROR: old_text matches {count} times — make it more specific"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return f"OK: replaced 1 occurrence in {ctx.jail.relative(path)}"


async def append_file(ctx: ToolContext, args: dict[str, Any]) -> str:
    content = str(args.get("content", ""))
    path = ctx.jail.resolve_for_write(str(args.get("path", "")))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(content)
    except OSError as e:
        return f"ERROR: could not append: {e}"
    return f"OK: appended {len(content)} chars to {ctx.jail.relative(path)}"


async def list_folder(ctx: ToolContext, args: dict[str, Any]) -> str:
    path = ctx.jail.resolve(str(args.get("path", ".")) or ".")
    if not path.exists():
        return f"ERROR: folder does not exist: {args.get('path')}"
    if not path.is_dir():
        return f"ERROR: not a folder: {args.get('path')}"
    recursive = bool(args.get("recursive", False))
    entries: list[str] = []
    try:
        if recursive:
            walker = sorted(
                walk_workspace(path),
                key=lambda item: (len(item.relative_to(path).parts), str(item).lower()),
            )
        else:
            walker = sorted(
                item for item in path.iterdir() if item.name not in VCS_NOISE_NAMES
            )
        for item in walker:
            if len(entries) >= MAX_LIST_ENTRIES:
                entries.append(f"... truncated at {MAX_LIST_ENTRIES} entries")
                break
            rel = ctx.jail.relative(item)
            entries.append(rel + ("/" if item.is_dir() else ""))
    except OSError as e:
        return f"ERROR: could not list folder: {e}"
    if not entries:
        return "(empty folder)"
    return "\n".join(entries)


async def delete_file(ctx: ToolContext, args: dict[str, Any]) -> str:
    path = ctx.jail.resolve_for_write(str(args.get("path", "")))
    if not path.exists():
        return f"ERROR: does not exist: {args.get('path')}"
    try:
        if path.is_dir():
            import shutil

            shutil.rmtree(path)
            return f"OK: deleted folder {ctx.jail.relative(path)}/"
        path.unlink()
    except OSError as e:
        return f"ERROR: could not delete: {e}"
    return f"OK: deleted {ctx.jail.relative(path)}"


def _file_tool(name: str, desc: str, props: dict, required: list[str], handler) -> Tool:
    return Tool(
        name=name,
        description=desc,
        parameters={
            "type": "object",
            "properties": props,
            "required": required,
        },
        handler=handler,
    )


_PATH = {"type": "string", "description": "Path relative to the workspace root"}

FILE_TOOLS: list[Tool] = [
    _file_tool(
        "read_file",
        "Read the text content of a file in the workspace. Large files are truncated.",
        {"path": _PATH},
        ["path"],
        read_file,
    ),
    _file_tool(
        "write_file",
        "Write text content to a file in the workspace, creating parent folders as needed. Overwrites existing files.",
        {"path": _PATH, "content": {"type": "string", "description": "Full file content"}},
        ["path", "content"],
        write_file,
    ),
    _file_tool(
        "edit_file",
        "Replace one exact occurrence of old_text with new_text in a file. Use for targeted edits instead of rewriting whole files.",
        {
            "path": _PATH,
            "old_text": {"type": "string", "description": "Exact text to find (must be unique in the file)"},
            "new_text": {"type": "string", "description": "Replacement text"},
        },
        ["path", "old_text", "new_text"],
        edit_file,
    ),
    _file_tool(
        "append_file",
        "Append text to the end of a file, creating it if needed.",
        {"path": _PATH, "content": {"type": "string"}},
        ["path", "content"],
        append_file,
    ),
    _file_tool(
        "list_folder",
        "List files and folders in the workspace. Set recursive=true to list the whole tree.",
        {
            "path": {**_PATH, "description": "Folder path relative to workspace root, or '.' for root"},
            "recursive": {"type": "boolean", "description": "List recursively", "default": False},
        },
        ["path"],
        list_folder,
    ),
    _file_tool(
        "delete_file",
        "Delete a file or folder (recursively) inside the workspace.",
        {"path": _PATH},
        ["path"],
        delete_file,
    ),
]

# re-exported so `from .files import FILE_TOOLS` is the only import needed
__all__ = ["FILE_TOOLS", "JailError", "SensitiveFileError"]
