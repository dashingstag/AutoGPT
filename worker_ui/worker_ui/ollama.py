"""Async client for Ollama's native HTTP API, focused on chat with tools."""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

import httpx
from pydantic import BaseModel

from .schemas import ModelInfo

DEFAULT_BASE_URL = "http://localhost:11434"


class OllamaError(Exception):
    pass


class ToolCall(BaseModel):
    id: str = ""
    name: str
    arguments: dict[str, Any]


class ChatResult(BaseModel):
    content: str = ""
    thinking: str = ""
    tool_calls: list[ToolCall] = []
    eval_count: int = 0
    prompt_eval_count: int = 0


# stream_cb(field, text) where field is "content" or "thinking"
StreamCallback = Callable[[str, str], Awaitable[None]]


class OllamaClient:
    def __init__(self, base_url: str = DEFAULT_BASE_URL, timeout: float = 600.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    async def health(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{self.base_url}/api/version")
                return resp.status_code == 200
        except httpx.HTTPError:
            return False

    async def list_models(self) -> list[ModelInfo]:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(f"{self.base_url}/api/tags")
                resp.raise_for_status()
        except httpx.HTTPError as e:
            raise OllamaError(f"cannot reach Ollama at {self.base_url}: {e}") from e
        models = []
        for m in resp.json().get("models", []):
            details = m.get("details", {})
            models.append(
                ModelInfo(
                    name=m.get("name", ""),
                    size=m.get("size", 0),
                    parameter_size=details.get("parameter_size", ""),
                    family=details.get("family", ""),
                    capabilities=m.get("capabilities", []),
                )
            )
        return models

    async def show_model(self, model: str) -> dict[str, Any]:
        """Return Ollama's /api/show metadata for one model (modelfile, system, parameters)."""
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.post(f"{self.base_url}/api/show", json={"model": model})
                resp.raise_for_status()
                return resp.json()
        except httpx.HTTPError:
            return {}

    async def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.7,
        context_tokens: int = 0,
        think: bool | None = None,
        stream_cb: StreamCallback | None = None,
        sampling: dict[str, Any] | None = None,
    ) -> ChatResult:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
            "options": {"temperature": temperature},
        }
        if context_tokens > 0:
            payload["options"]["num_ctx"] = context_tokens
        if sampling:
            payload["options"].update({k: v for k, v in sampling.items() if v is not None})
        if tools:
            payload["tools"] = tools
        if think is not None:
            payload["think"] = think

        content_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        eval_count = 0
        prompt_eval_count = 0

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                async with client.stream(
                    "POST",
                    f"{self.base_url}/api/chat",
                    json=payload,
                ) as resp:
                    if resp.status_code != 200:
                        body = (await resp.aread()).decode("utf-8", errors="replace")
                        raise OllamaError(
                            f"ollama returned {resp.status_code}: {body[:500]}"
                        )
                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue
                        try:
                            chunk = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if chunk.get("error"):
                            raise OllamaError(str(chunk["error"]))
                        msg = chunk.get("message") or {}
                        piece = msg.get("content") or ""
                        if piece:
                            content_parts.append(piece)
                            if stream_cb:
                                await stream_cb("content", piece)
                        think_piece = msg.get("thinking") or ""
                        if think_piece:
                            thinking_parts.append(think_piece)
                            if stream_cb:
                                await stream_cb("thinking", think_piece)
                        for tc in msg.get("tool_calls") or []:
                            fn = tc.get("function") or {}
                            args = fn.get("arguments") or {}
                            if isinstance(args, str):
                                try:
                                    args = json.loads(args)
                                except json.JSONDecodeError:
                                    args = {}
                            tool_calls.append(
                                ToolCall(
                                    id=tc.get("id", ""),
                                    name=fn.get("name", ""),
                                    arguments=args,
                                )
                            )
                        if chunk.get("done"):
                            eval_count = chunk.get("eval_count", 0)
                            prompt_eval_count = chunk.get("prompt_eval_count", 0)
        except httpx.ConnectError as e:
            raise OllamaError(
                f"cannot connect to Ollama at {self.base_url} — is it running?"
            ) from e
        except httpx.TimeoutException as e:
            raise OllamaError(f"ollama request timed out: {e}") from e
        except httpx.HTTPError as e:
            raise OllamaError(f"ollama HTTP error: {e}") from e

        return ChatResult(
            content="".join(content_parts),
            thinking="".join(thinking_parts),
            tool_calls=tool_calls,
            eval_count=eval_count,
            prompt_eval_count=prompt_eval_count,
        )


def merge_tool_calls(calls: list[ToolCall]) -> list[ToolCall]:
    """Defensive: drop calls with no name (stream artefacts)."""
    return [c for c in calls if c.name]
