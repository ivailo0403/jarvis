"""Local brain: a model served by Ollama (http://localhost:11434)."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx

from .base import NO_SIGHT, BrainError, BrainReply, ToolCall, ToolSpec


def to_ollama_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m["role"]
        if role == "assistant" and m.get("tool_calls"):
            out.append(
                {
                    "role": "assistant",
                    "content": m.get("content") or "",
                    "tool_calls": [
                        {"function": {"name": tc.name, "arguments": tc.arguments}}
                        for tc in m["tool_calls"]
                    ],
                }
            )
        elif role == "tool":
            content = m["content"] + ("\n" + NO_SIGHT if m.get("image") else "")
            out.append({"role": "tool", "content": content, "tool_name": m.get("name", "")})
        else:
            out.append({"role": role, "content": m.get("content") or ""})
    return out


def to_ollama_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
        }
        for t in tools
    ]


def parse_ollama_reply(data: dict[str, Any]) -> BrainReply:
    msg = data.get("message") or {}
    calls: list[ToolCall] = []
    for raw in msg.get("tool_calls") or []:
        fn = raw.get("function") or {}
        args = fn.get("arguments") or {}
        if isinstance(args, str):  # some models return a JSON string
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {"_raw": args}
        calls.append(ToolCall(id=raw.get("id") or uuid.uuid4().hex[:8], name=fn.get("name", ""), arguments=args))
    usage = None
    if data.get("eval_count") is not None:
        usage = {"model": str(data.get("model") or ""), "cloud": False, "in": int(data.get("prompt_eval_count") or 0),
                 "out": int(data.get("eval_count") or 0)}
        if data.get("eval_duration"):
            usage["tps"] = round(int(data["eval_count"]) / (int(data["eval_duration"]) / 1e9), 1)
    return BrainReply(text=(msg.get("content") or "").strip(), tool_calls=calls, usage=usage)


class OllamaBrain:
    name = "ollama"
    vision = False

    def __init__(self, model: str, host: str = "http://localhost:11434", options: dict | None = None,
                 think: bool = False, timeout: float = 300.0):
        self.model = model
        self.host = host.rstrip("/")
        self.options = options or {}
        self.think = think
        self._http = httpx.Client(timeout=timeout)

    def context_size(self) -> int:
        return int(self.options.get("num_ctx") or 0) or 8192

    def available(self) -> bool:
        try:
            r = self._http.get(f"{self.host}/api/tags", timeout=3)
            r.raise_for_status()
            names = {m.get("name", "") for m in r.json().get("models", [])}
            return any(n == self.model or n.split(":")[0] == self.model for n in names) or self.model in names
        except Exception:
            return False

    def chat(self, messages: list[dict[str, Any]], tools: list[ToolSpec]) -> BrainReply:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": to_ollama_messages(messages),
            "stream": False,
            "options": self.options,
            "think": self.think,
        }
        if tools:
            payload["tools"] = to_ollama_tools(tools)
        try:
            r = self._http.post(f"{self.host}/api/chat", json=payload)
        except httpx.HTTPError as e:
            raise BrainError(f"Can't reach Ollama at {self.host}. Is it running? ({e})") from e
        if r.status_code == 404:
            raise BrainError(f"Ollama has no model '{self.model}'. Run: ollama pull {self.model}")
        if r.status_code >= 400:
            raise BrainError(f"Ollama error {r.status_code}: {r.text[:300]}")
        return parse_ollama_reply(r.json())
