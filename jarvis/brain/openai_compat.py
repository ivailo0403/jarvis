"""Local brain through any OpenAI-compatible server.

Main use: llama.cpp's `llama-server` with the Vulkan backend, which is the
fastest way to run a model on AMD cards that ROCm doesn't support (e.g. the
RX 5700 XT). Also works with LM Studio, vLLM, or anything that speaks
/v1/chat/completions with tools.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any, Callable

import httpx

from .base import NO_SIGHT, BrainError, BrainReply, ToolCall, ToolSpec

log = logging.getLogger(__name__)

# A tool that never exists: the warm-up renders the prompt with and without it to find where the
# request-specific part of the tool list would start.
PROBE = ToolSpec("zz_warm_probe", "Probe.", {"type": "object", "properties": {}})


def to_openai_messages(messages: list[dict[str, Any]], vision: bool = False,
                       extra: Callable[[dict[str, Any]], dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Neutral messages to the OpenAI wire format. Tool results can't hold pictures there, so a
    picture goes in a user message right after the run of tool results it belongs to (llama-server
    with --mmproj reads image_url data URLs); without vision the tool result says it wasn't shown.
    `extra` may add fields of the backend's own to a tool-call step (OpenRouter: the reasoning that
    came with it)."""
    out: list[dict[str, Any]] = []
    pics: list[dict[str, Any]] = []

    def flush() -> None:
        if pics:
            out.append({"role": "user", "content": [{"type": "text", "text": "Picture(s) from the step above:"}, *pics]})
            pics.clear()

    for m in messages:
        role = m["role"]
        if role != "tool":
            flush()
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
            if extra is not None:
                out[-1].update(extra(m))
        elif role == "tool":
            content = m["content"]
            img = m.get("image")
            if img and vision:
                pics.append({"type": "image_url", "image_url": {"url": f"data:{img['media_type']};base64,{img['data']}"}})
            elif img:
                content += "\n" + NO_SIGHT
            out.append({"role": "tool", "tool_call_id": m.get("tool_call_id", ""), "content": content})
        else:
            img = m.get("image")
            if img and role == "user" and vision:  # a photo the user attached in chat
                out.append({"role": "user", "content": [
                    {"type": "text", "text": m.get("content") or ""},
                    {"type": "image_url", "image_url": {"url": f"data:{img['media_type']};base64,{img['data']}"}}]})
            elif img and role == "user":
                out.append({"role": "user", "content": (m.get("content") or "") + "\n" + NO_SIGHT})
            else:
                out.append({"role": role, "content": m.get("content") or ""})
    flush()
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
    u, t = data.get("usage") or {}, data.get("timings") or {}
    usage = {"model": str(data.get("model") or ""), "cloud": False, "in": int(u.get("prompt_tokens") or 0),
             "out": int(u.get("completion_tokens") or 0), "cache_read": int(t.get("cache_n") or 0)}
    if t.get("predicted_per_second"):
        usage["tps"] = round(float(t["predicted_per_second"]), 1)
    return BrainReply(text=text.strip(), tool_calls=calls, usage=usage if (u or t) else None)


class OpenAICompatBrain:
    name = "llama.cpp"

    def __init__(self, base_url: str = "http://127.0.0.1:8080/v1", model: str = "jarvis",
                 api_key: str = "none", options: dict | None = None, think: bool = False, timeout: float = 300.0,
                 vision: bool = False):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.options = options or {}
        self.think = think
        self.vision = vision  # the server was started with the model's vision part (--mmproj)
        self._http = httpx.Client(timeout=timeout, headers={"Authorization": f"Bearer {api_key}"})
        self._ctx: int | None = None  # the server's window in tokens, once known
        self.warmed_tokens = 0  # how many tokens the last warm-up left in the server's cache

    def _root(self) -> str:
        return self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url

    def context_size(self) -> int:
        """How many tokens one request may hold: llama-server says so at /props (its -c, per slot).
        Until it answers, the configured num_ctx, else 16384."""
        if self._ctx is None:
            try:
                r = self._http.get(f"{self._root()}/props", timeout=3)
                if r.status_code == 200:
                    d = r.json()
                    n = int((d.get("default_generation_settings") or {}).get("n_ctx") or d.get("n_ctx") or 0)
                    if n > 0:
                        self._ctx = n
            except Exception:
                pass
        return self._ctx or int(self.options.get("num_ctx") or 0) or 16384

    def available(self) -> bool:
        try:
            r = self._http.get(f"{self.base_url}/models", timeout=3)
            return r.status_code == 200
        except Exception:
            return False

    def warm(self, messages: list[dict[str, Any]], tools: list[ToolSpec]) -> bool:
        """Have the server read the fixed start of every request (instructions and the steady tool list)
        once, now, and keep it: the first real question then starts in seconds instead of about 40-50
        (home PC). Exactly that start and nothing after it (see warm_prefix); servers without the
        llama.cpp endpoints for that get the old way, a one-token answer to the same start."""
        try:
            self.warmed_tokens = self.warm_prefix(messages, tools)
            if self.warmed_tokens:
                return True
        except Exception as e:  # an older or different server: fall back
            log.info("exact warm-up unavailable (%s); warming with a short answer", e)
        try:
            self._post(messages, tools, {"max_tokens": 1})
            return True
        except BrainError:
            return False

    def warm_prefix(self, messages: list[dict[str, Any]], tools: list[ToolSpec], margin: int = 4) -> int:
        """Read into the server's cache exactly the part every request starts with, and nothing more.

        Qwen3.5 is a hybrid model: llama.cpp can reuse its cache only when everything cached is the
        start of the new prompt. A warm-up that went on past that point (a "Hello" turn, or the tool
        list ending where real requests add their own tools) was useless: ~8,000 tokens read again,
        ~41 s. So: render the prompt with these tools and with one more (llama-server /apply-template);
        where the two first differ is where a request's own tools would begin. Take the tokens before
        that point, less a few in case the cut changes how the last word splits (/tokenize), and have
        the server read just those (/completion with n_predict 0: "the prompt is evaluated into the
        cache"). Returns how many tokens it read, 0 if there was too little to bother."""
        root = self._root()

        def render(ts: list[ToolSpec]) -> str:
            body = self._payload(messages, ts)
            r = self._http.post(f"{root}/apply-template", json=body, timeout=30)
            r.raise_for_status()
            return str(r.json()["prompt"])

        plain, probed = render(list(tools)), render([*tools, PROBE])
        n = 0
        for x, y in zip(plain, probed):
            if x != y:
                break
            n += 1
        if n >= len(plain):
            return 0  # the tool list made no difference: nothing to go by
        limit = len(probed[:n].encode("utf-8"))

        def tokenize(text: str, special: bool) -> list:
            r = self._http.post(f"{root}/tokenize", json={"content": text, "add_special": special, "with_pieces": True},
                                timeout=30)
            r.raise_for_status()
            return list(r.json().get("tokens") or [])

        ids, used = [], 0
        for t in tokenize(probed, False):
            piece = t.get("piece", "")
            used += len(piece) if isinstance(piece, list) else len(str(piece).encode("utf-8"))
            if used > limit:
                break
            ids.append(int(t["id"]))
        ids = ids[: max(0, len(ids) - margin)]
        if len(ids) < 64:
            return 0
        lead = [int(t["id"]) for t in tokenize("", True)]  # a BOS token the server adds by itself, if any
        if lead and ids[: len(lead)] != lead:
            ids = lead + ids
        r = self._http.post(f"{root}/completion", json={"prompt": ids, "n_predict": 0, "cache_prompt": True})
        r.raise_for_status()
        return len(ids)

    can_require_tool = True  # tool_choice "required" (llama.cpp forces a tool call with a grammar)

    def chat(self, messages: list[dict[str, Any]], tools: list[ToolSpec], require_tool: bool = False) -> BrainReply:
        if require_tool and tools:
            try:
                return parse_openai_reply(self._post(messages, tools, {"tool_choice": "required"}))
            except BrainError as e:
                if "Can't reach" in str(e):
                    raise
                # A server that doesn't know "required": ask the normal way.
        return parse_openai_reply(self._post(messages, tools))

    def _payload(self, messages: list[dict[str, Any]], tools: list[ToolSpec]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": to_openai_messages(messages, self.vision),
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
        return payload

    def _post(self, messages: list[dict[str, Any]], tools: list[ToolSpec], extra: dict | None = None) -> dict:
        payload = self._payload(messages, tools)
        payload.update(extra or {})
        try:
            r = self._http.post(f"{self.base_url}/chat/completions", json=payload)
        except httpx.HTTPError as e:
            raise BrainError(f"Can't reach the model server at {self.base_url}. Restart JARVIS, or see data/logs/brain.log ({e})") from e
        if r.status_code >= 400:
            m = re.search(r'"n_ctx"\s*:\s*(\d+)', r.text)
            if m:  # "request exceeds the available context size": now we know the window for sure
                self._ctx = int(m.group(1))
            raise BrainError(f"Model server error {r.status_code}: {r.text[:300]}")
        return r.json()
