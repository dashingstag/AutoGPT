"""Web fetch tool — opt-in per worker."""

from __future__ import annotations

import re
from typing import Any

import httpx

from . import Tool, ToolContext

MAX_PAGE_CHARS = 15000

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_WS_RE = re.compile(r"\n{3,}")


def html_to_text(html: str) -> str:
    text = _SCRIPT_RE.sub(" ", html)
    text = _TAG_RE.sub(" ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = _WS_RE.sub("\n\n", text)
    return text.strip()


async def web_fetch(ctx: ToolContext, args: dict[str, Any]) -> str:
    url = str(args.get("url", "")).strip()
    if not url.startswith(("http://", "https://")):
        return "ERROR: url must start with http:// or https://"
    try:
        async with httpx.AsyncClient(
            timeout=30, follow_redirects=True, max_redirects=3
        ) as client:
            resp = await client.get(url, headers={"User-Agent": "worker-studio/0.1"})
    except httpx.HTTPError as e:
        return f"ERROR: fetch failed: {e}"
    ctype = resp.headers.get("content-type", "")
    body = resp.text
    if "html" in ctype:
        body = html_to_text(body)
    if len(body) > MAX_PAGE_CHARS:
        body = body[:MAX_PAGE_CHARS] + f"\n[truncated — page was {len(resp.text)} chars]"
    return f"status: {resp.status_code}\n{body}"


WEB_TOOLS: list[Tool] = [
    Tool(
        name="web_fetch",
        description="Fetch a web page or URL and return its text content (HTML is stripped to text).",
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "The URL to fetch"},
            },
            "required": ["url"],
        },
        handler=web_fetch,
        requires="web",
    )
]
