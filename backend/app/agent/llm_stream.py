"""Assemble OpenAI-compatible SSE deltas for the normal tool and verification pipeline."""

import json
from collections.abc import Iterable, Iterator
from typing import Any

import httpx

_MAX_BYTES = 2 * 1024 * 1024


class IncompleteModelStream(httpx.ReadError):
    """The request was dispatched but its terminal result could not be confirmed."""


def _events(chunks: Iterable[bytes]) -> Iterator[bytes]:
    pending = b""
    data: list[bytes] = []
    total_bytes = 0
    for chunk in chunks:
        total_bytes += len(chunk)
        if total_bytes > _MAX_BYTES:
            raise IncompleteModelStream("Model stream exceeded its response limit")
        lines = (pending + chunk).split(b"\n")
        pending = lines.pop()
        for raw in lines:
            line = raw.removesuffix(b"\r")
            if not line and data:
                yield b"\n".join(data)
                data.clear()
            elif line.startswith(b"data:"):
                data.append(line[5:].removeprefix(b" "))


def read_chat_stream(response: httpx.Response, body: dict[str, Any]) -> None:
    """Keep available usage on failure and publish only after a complete terminal frame."""
    text: list[str] = []
    tool_calls: dict[int, dict] = {}
    reason = None
    try:
        for frame in _events(response.iter_bytes()):
            if frame == b"[DONE]":
                if not reason:
                    break
                body["choices"] = [{"finish_reason": reason, "message": {
                    "content": "".join(text), "tool_calls": [tool_calls[i] for i in sorted(tool_calls)],
                }}]
                return
            event = json.loads(frame)
            if not isinstance(event, dict) or event.get("error"):
                break
            if isinstance(event.get("usage"), dict):
                body["usage"] = event["usage"]
            if isinstance(event.get("model"), str):
                body["model"] = event["model"]
            for choice in event["choices"]:
                if choice["index"] != 0:
                    continue
                reason = choice.get("finish_reason") or reason
                delta = choice["delta"]
                if isinstance(delta.get("content"), str):
                    text.append(delta["content"])
                for part in delta.get("tool_calls") or ():
                    index = part["index"]
                    if type(index) is not int or not 0 <= index <= 127:
                        raise ValueError("Invalid tool call index")
                    target = tool_calls.setdefault(index, {"id": "", "function": {"name": "", "arguments": ""}})
                    target["id"] += part.get("id") or ""
                    for field in ("name", "arguments"):
                        target["function"][field] += (part.get("function") or {}).get(field) or ""
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise IncompleteModelStream("Invalid model stream frame") from None
    raise IncompleteModelStream("Model stream ended without a terminal frame")
