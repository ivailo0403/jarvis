"""Optional cloud brain: Claude via the Anthropic API.

Off by default. Used only when you turn it on in config.yaml and set the
ANTHROPIC_API_KEY environment variable. It is the "heavy reasoning" seam:
the local model handles everyday turns, and you can send a hard question here
with `/cloud ...`.
"""

from __future__ import annotations

import os
from typing import Any

from .base import BrainError, BrainReply, ToolCall, ToolSpec


def to_claude(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    system_parts: list[str] = []
    out: list[dict[str, Any]] = []

    def push(role: str, block: dict[str, Any]) -> None:
        if out and out[-1]["role"] == role:
            out[-1]["content"].append(block)
        else:
            out.append({"role": role, "content": [block]})

    for m in messages:
        role = m["role"]
        if role == "system":
            system_parts.append(m["content"])
        elif role == "user":
            push("user", {"type": "text", "text": m["content"]})
        elif role == "assistant":
            if m.get("content"):
                push("assistant", {"type": "text", "text": m["content"]})
            for tc in m.get("tool_calls") or []:
                push("assistant", {"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments})
        elif role == "tool":
            push("user", {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]})
    return "\n\n".join(system_parts), out


class ClaudeBrain:
    name = "claude"

    def __init__(self, model: str = "claude-sonnet-5-5", max_tokens: int = 4096):
        self.model = model
        self.max_tokens = max_tokens
        self._client = None

    def _get(self):
        if self._client is None:
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise BrainError("Cloud brain needs the ANTHROPIC_API_KEY environment variable.")
            try:
                import anthropic
            except ImportError as e:
                raise BrainError("Cloud brain needs: pip install anthropic") from e
            self._client = anthropic.Anthropic()
        return self._client

    def available(self) -> bool:
        return bool(os.environ.get("ANTHROPIC_API_KEY"))

    def chat(self, messages: list[dict[str, Any]], tools: list[ToolSpec]) -> BrainReply:
        system, msgs = to_claude(messages)
        kwargs: dict[str, Any] = {"model": self.model, "max_tokens": self.max_tokens, "messages": msgs}
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools
            ]
        try:
            resp = self._get().messages.create(**kwargs)
        except BrainError:
            raise
        except Exception as e:  # network, auth, rate limit
            raise BrainError(f"Claude API error: {e}") from e
        text, calls = [], []
        for block in resp.content:
            if block.type == "text":
                text.append(block.text)
            elif block.type == "tool_use":
                calls.append(ToolCall(id=block.id, name=block.name, arguments=dict(block.input)))
        return BrainReply(text="\n".join(text).strip(), tool_calls=calls)
