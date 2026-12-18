"""Cloud brain: Claude via the Anthropic API.

The local model handles everyday turns for free. Pick "Claude" on the dashboard
for a much stronger brain, or "Auto" to have Claude take over a request when the
local brain gets stuck. Claude costs money per use, billed to your Claude Console
account (platform.claude.com), which is separate from a Claude chat subscription.

Credentials, first found wins:
  1. data/anthropic.key: an API key used by JARVIS alone (the dashboard writes it;
     it is never shown again and never leaves this PC except to Anthropic);
  2. the ANTHROPIC_API_KEY environment variable;
  3. an `ant auth login` sign-in on this PC.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from .base import BrainError, BrainReply, ToolCall, ToolSpec

log = logging.getLogger(__name__)

MODELS = {
    "claude-opus-5-5": "Claude Opus 5.5",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-haiku-5-5": "Claude Haiku 5.5",
}
DEFAULT_MODEL = "claude-opus-5-5"
# Server-side fallback reruns a declined request on another model. Haiku 5.5 has none.
WITH_FALLBACK = {"claude-opus-5-5", "claude-sonnet-5-5"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Lets a request go on, minus the reasoning, if an earlier step was changed (e.g. an old page view
# shortened) instead of failing with a 400.
BINDING_BETA = "thinking-binding-controls-2026-08-01"
STEP_TYPES = {"thinking", "redacted_thinking", "tool_use"}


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
            if m.get("image"):  # a photo the user attached in chat
                img = m["image"]
                push("user", {"type": "image", "source": {"type": "base64",
                     "media_type": img["media_type"], "data": img["data"]}})
        elif role == "assistant":
            if m.get("raw"):  # Claude's own turn: sent back exactly as it came, reasoning included
                for block in m["raw"]:
                    push("assistant", block)
                continue
            if m.get("content"):
                push("assistant", {"type": "text", "text": m["content"]})
            for tc in m.get("tool_calls") or []:
                push("assistant", {"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments})
        elif role == "tool":
            content: Any = m["content"]
            if m.get("image"):
                img = m["image"]
                content = [{"type": "text", "text": m["content"]},
                           {"type": "image", "source": {"type": "base64", "media_type": img["media_type"], "data": img["data"]}}]
            push("user", {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": content})
    return "\n\n".join(system_parts), out


def _echo(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What to send back next time. After a mid-answer fallback, steps before the last `fallback`
    block are left out (the fallback block itself stays where it was)."""
    last = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=-1)
    return [b for i, b in enumerate(blocks) if i >= last or b.get("type") not in STEP_TYPES]


def _signed_in() -> bool:
    """An `ant auth login` profile on this PC (the SDK reads it by itself)."""
    roots = [os.environ.get("ANTHROPIC_CONFIG_DIR"), os.environ.get("APPDATA") and str(Path(os.environ["APPDATA"]) / "Anthropic"),
             str(Path.home() / ".config" / "anthropic")]
    return any(r and (Path(r) / "configs").is_dir() for r in roots)


class ClaudeBrain:
    name = "claude"
    vision = True

    def __init__(self, model: str = DEFAULT_MODEL, max_tokens: int = 16000, effort: str = "medium",
                 key_file: Path | None = None):
        self.model = model if model in MODELS else DEFAULT_MODEL
        self.max_tokens = max_tokens
        self.effort = effort
        self.key_file = key_file
        self._client = None
        self._client_key: str | None = None

    @property
    def label(self) -> str:
        return MODELS.get(self.model, self.model)

    def _key(self) -> str:
        if self.key_file and self.key_file.is_file():
            return self.key_file.read_text(encoding="utf-8").strip()
        return ""

    def _get(self):
        key = self._key()
        if self._client is None or key != self._client_key:
            try:
                import anthropic
            except ImportError as e:
                raise BrainError("The Claude brain needs: pip install -r requirements-cloud.txt") from e
            self._client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
            self._client_key = key
        return self._client

    def available(self) -> bool:
        return bool(self._key() or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
                    or _signed_in())

    def warm(self, messages: list[dict[str, Any]], tools: list[ToolSpec]) -> bool:
        """Load the library and open the connection before the first question, with the free token
        counter (no answer is made, nothing is billed)."""
        try:
            system, msgs = to_claude(messages)
            kwargs: dict[str, Any] = {"model": self.model, "messages": msgs}
            if system:
                kwargs["system"] = system
            if tools:
                kwargs["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools]
            self._get().messages.count_tokens(**kwargs)
            return True
        except Exception as e:
            log.info("Claude warm-up skipped: %s", _short(e) if not isinstance(e, BrainError) else e)
            return False

    def chat(self, messages: list[dict[str, Any]], tools: list[ToolSpec]) -> BrainReply:
        system, msgs = to_claude(messages)
        betas = [BINDING_BETA]
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,  # thinking counts toward it too
            "messages": msgs,
            "thinking": {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}},
            "output_config": {"effort": self.effort},
            "cache_control": {"type": "ephemeral"},  # the system prompt, tools and history are re-read cheaply
        }
        if self.model in WITH_FALLBACK:
            betas.append(FALLBACK_BETA)
            kwargs["fallbacks"] = "default"
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools
            ]
        try:
            resp = self._get().beta.messages.create(betas=betas, **kwargs)
        except BrainError:
            raise
        except Exception as e:  # network, sign-in, credit, rate limit
            raise BrainError(f"Claude API error: {_short(e)}") from e
        usage = _usage(resp, self.model)
        if resp.stop_reason == "refusal":
            return BrainReply(text="Claude declined to help with that one.", usage=usage)
        text, calls, raw = [], [], []
        for block in resp.content:
            raw.append(block.to_dict(mode="json") if hasattr(block, "to_dict") else dict(block))
            if block.type == "text":
                text.append(block.text)
            elif block.type == "tool_use":
                calls.append(ToolCall(id=block.id, name=block.name, arguments=dict(block.input or {})))
        return BrainReply(text="\n".join(text).strip(), tool_calls=calls, raw=_echo(raw), usage=usage)


def _usage(resp: Any, model: str) -> dict[str, Any]:
    """Tokens as Claude counted them, for the meter (the model that answered: a fallback may differ)."""
    u = getattr(resp, "usage", None)
    n = lambda name: int(getattr(u, name, 0) or 0) if u is not None else 0  # noqa: E731
    return {"model": str(getattr(resp, "model", "") or model), "cloud": True, "in": n("input_tokens"),
            "out": n("output_tokens"), "cache_read": n("cache_read_input_tokens"),
            "cache_write": n("cache_creation_input_tokens")}


def _short(e: Exception) -> str:
    msg = str(e)
    if "credit balance" in msg:
        return "your Claude Console account has no credit left. Add some under Billing at platform.claude.com."
    if "authentication" in msg.lower() or "401" in msg or "resolve authentication" in msg:
        return "JARVIS isn't signed in to Claude. Add your API key on the dashboard (Brain, then Claude key)."
    return msg[:300]
