"""Local brain through any OpenAI-compatible server.

Main use: llama.cpp's `llama-server` with the Vulkan backend, which is the
fastest way to run a model on AMD cards that ROCm doesn't support (e.g. the
RX 5700 XT). Also works with LM Studio, vLLM, or anything that speaks
/v1/chat/completions with tools.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

import httpx

from .base import BrainError, BrainReply, ToolCall, ToolSpec


def to_openai_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m["role"]
        if role == "assistant" and m.get("tool_calls"):
            out.append({
                "role": "assistant",
                "content": m.get("content") or "",
                "tool_calls": [
                    {"id": tc.id, "type": "function",
                     "function": {"name": tc.name, "arguments": json.dumps(tc.arguments, ensure_ascii=False)}}
                    for tc in m["tool_calls"]
                ],
            })
        elif role == "tool":
            out.append({"role": "tool", "tool_call_id": m.get("tool_call_id", ""), "content": m["content"]})
        else:
            out.append({"role": role, "content": m.get("content") or ""})
    return out


def parse_openai_reply(data: dict[str, Any]) -> BrainReply:
    choices = data.get("choices") or [{}]
    msg = choices[0].get("message") or {}
    calls: list[ToolCall] = []
    for raw in msg.get("tool_calls") or []:
        fn = raw.get("function") or {}
        args = fn.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except json.JSONDecodeError:
                args = {"_raw": args}
        calls.append(ToolCall(id=raw.get("id") or uuid.uuid4().hex[:8], name=fn.get("name", ""), arguments=args))
    # With thinking on, servers normally return the reasoning separately; drop it if it came inline.
    text = re.sub(r"^.*?</think>", "", msg.get("content") or "", flags=re.S) if "</think>" in (msg.get("content") or "") else msg.get("content") or ""
    return BrainReply(text=text.strip(), tool_calls=calls)


class OpenAICompatBrain:
    name = "llama.cpp"

    def __init__(self, base_url: str = "http://127.0.0.1:8080/v1", model: str = "jarvis",
                 api_key: str = "none", options: dict | None = None, think: bool = False, timeout: float = 300.0):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.options = options or {}
        self.think = think
        self._http = httpx.Client(timeout=timeout, headers={"Authorization": f"Bearer {api_key}"})

    def available(self) -> bool:
        try:
            r = self._http.get(f"{self.base_url}/models", timeout=3)
            return r.status_code == 200
        except Exception:
            return False

    def chat(self, messages: list[dict[str, Any]], tools: list[ToolSpec]) -> BrainReply:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": to_openai_messages(messages),
            "temperature": self.options.get("temperature", 0.4),
            "stream": False,
            # Qwen-style templates: switch long "thinking" on/off. Ignored by servers that don't know it.
            "chat_template_kwargs": {"enable_thinking": self.think},
        }
        if tools:
            payload["tools"] = [
                {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
                for t in tools
            ]
        try:
            r = self._http.post(f"{self.base_url}/chat/completions", json=payload)
        except httpx.HTTPError as e:
            raise BrainError(f"Can't reach the model server at {self.base_url}. Restart JARVIS, or see data/logs/brain.log ({e})") from e
        if r.status_code >= 400:
            raise BrainError(f"Model server error {r.status_code}: {r.text[:300]}")
        return parse_openai_reply(r.json())
