"""The brain interface.

Every model backend (local Ollama, cloud Claude, anything later) implements
`Brain.chat`. The rest of JARVIS only ever talks to this interface, so a new
backend is one new file, not a rewrite.

Messages use one neutral shape, close to the OpenAI/Ollama format:
    {"role": "system" | "user" | "assistant" | "tool", "content": str,
     "tool_calls": [ToolCall, ...]  (assistant only, optional),
     "tool_call_id": str, "name": str, "image": {media_type, data, ...}  (tool only)}
Each backend converts to and from its own wire format.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolSpec:
    """What a brain sees of a tool: name, description and JSON-schema params."""

    name: str
    description: str
    parameters: dict[str, Any]
    # Claude only: leave the schema out of the prompt until Claude's tool search finds it (see
    # toolpick.for_claude). Other brains ignore it.
    defer: bool = False


@dataclass
class BrainReply:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    # The backend's own record of the turn, sent back unchanged on the next call (Claude's
    # reasoning blocks). None for backends that need nothing more than text and tool calls.
    raw: list[dict[str, Any]] | None = None
    # Anything else a backend wants kept with a tool-call step and handed back to it alone, under its own
    # name: {"openrouter": {"model", "reasoning_details"}}. Other backends never look at it.
    extra: dict[str, Any] | None = None
    # Tokens and model for the speed-and-cost meter: {"model", "in", "out", "cache_read", "cache_write",
    # "cloud": bool, "tps": tokens a second}. None when the backend didn't say.
    usage: dict[str, Any] | None = None


NO_SIGHT = "(A picture was taken, but this brain can't see pictures.)"


class BrainError(RuntimeError):
    """The backend could not answer (not running, model missing, network, ...)."""


class Brain(Protocol):
    name: str
    vision: bool  # True if it can be shown pictures (a tool message's "image")

    def chat(self, messages: list[dict[str, Any]], tools: list[ToolSpec]) -> BrainReply:
        """Answer the conversation, optionally asking for tool calls."""
        ...

    def available(self) -> bool:
        """Cheap check that the backend can be reached."""
        ...
