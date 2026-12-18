"""Cloud brain through OpenRouter: one account and one key for models from many makers.

Pick one on the dashboard (Brain). The ready-made choices:
  deepseek/deepseek-v4.1-flash    DeepSeek V4.1 Flash   quick and very cheap, sees pictures
  deepseek/deepseek-v4-pro-0813   DeepSeek V4 Pro       DeepSeek's strongest, text only
  anthropic/claude-fable-5.2      Claude Fable 5.2      first on the Artificial Analysis Intelligence Index in
                                                        December 2026, and priced like it ($8 in, $40 out per
                                                        million tokens: many times DeepSeek V4 Pro)
More can be listed in config.yaml under brain.openrouter.models. The local brain and the direct Claude
brain stay exactly as they were; this is one more thing the Brain switch can point at.

The key, first found wins:
  1. data/openrouter.key (the dashboard writes it; it is never shown again and no tool can read it);
  2. the OPENROUTER_API_KEY environment variable.
OpenRouter bills its own account (openrouter.ai, Credits). What you ask, and the pages and files read for
it, go to OpenRouter and on to the company that runs the model you picked.
"""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from .base import BrainError, BrainReply, ToolSpec
from .openai_compat import parse_openai_reply, to_openai_messages

log = logging.getLogger(__name__)

URL = "https://openrouter.ai/api/v1"
# vision: the model takes pictures. effort: how hard it thinks before acting unless config says otherwise
# (a voice assistant wants the quick model quick).
MODELS: dict[str, dict[str, Any]] = {
    "deepseek/deepseek-v4.1-flash": {"label": "DeepSeek V4.1 Flash", "about": "quick and cheap", "vision": True,
                                     "effort": "low"},
    "deepseek/deepseek-v4-pro-0813": {"label": "DeepSeek V4 Pro", "about": "stronger, text only", "vision": False,
                                      "effort": "medium"},
    "anthropic/claude-fable-5.2": {"label": "Claude Fable 5.2", "about": "the strongest, costs the most",
                                   "vision": True, "effort": "medium"},
}
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash"
EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
CHARS_PER_TOKEN = 3.3  # as toolpick counts tool schemas
RETRY = {429, 502, 503, 529}  # busy or a provider hiccup: worth one more try
GIVE_UP_ECHO = 3  # after this many refusals a model's reasoning is no longer sent back to it
# The check's own tool (see test): made up, so a real round trip can be tried without touching the PC.
PROBE = ToolSpec("get_weather", "The weather in a city right now.",
                 {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]})


class Refused(BrainError):
    """OpenRouter, or the provider behind it, turned the request down."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def more_models(listed: Any) -> dict[str, dict[str, Any]]:
    """Extra choices from config.yaml: {"maker/model-id": "Name"} or {"maker/model-id": {label, about, vision, effort}}."""
    out: dict[str, dict[str, Any]] = {}
    for mid, v in (listed or {}).items() if isinstance(listed, dict) else []:
        mid = str(mid).strip()
        if "/" not in mid:  # every OpenRouter id is maker/model; anything else is a typo
            log.warning("brain.openrouter.models: %r is not an OpenRouter model id (maker/model), left out", mid)
            continue
        d = dict(v) if isinstance(v, dict) else {"label": str(v or "")}
        effort = str(d.get("effort") or "medium")
        out[mid] = {"label": str(d.get("label") or mid), "about": str(d.get("about") or ""),
                    "vision": bool(d.get("vision", False)), "effort": effort if effort in EFFORTS else "medium"}
    return out


class OpenRouterBrain:
    name = "openrouter"
    can_require_tool = False  # OpenRouter documents tool_choice none, auto or one named tool, not "required"
    tool_limit = 128  # most providers take no more tools than this in one request
    not_connected = ("OpenRouter isn't connected yet, sir. Add your OpenRouter API key on the dashboard (Brain, with "
                     "an OpenRouter model picked), or switch me back to Local.")

    def __init__(self, model: str = DEFAULT_MODEL, key_file: Path | None = None, max_tokens: int = 16000,
                 effort: str = "", tool_tokens: int = 24000, provider: dict | None = None, models: Any = None,
                 timeout: float = 600.0, transport: httpx.BaseTransport | None = None):
        self.models = {**{k: dict(v) for k, v in MODELS.items()}, **more_models(models)}
        self.model = model if model in self.models else DEFAULT_MODEL
        self.key_file = key_file
        self.max_tokens = int(max_tokens)
        self.effort = effort if effort in EFFORTS else ""  # "" = each model's own
        self.think = False  # the agent switches it on for one call when the last steps got nowhere
        # These models have no tool search of their own, so the agent sends the tools that fit the request,
        # within this many characters of schemas (see Agent._cloud_tools).
        self.tool_budget = int(max(2000, int(tool_tokens)) * CHARS_PER_TOKEN)
        self.provider = dict(provider or {})  # OpenRouter's routing preferences, passed on as they are
        self._http = httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0), transport=transport)
        self._sleep = time.sleep
        self._echo_refused: dict[str, int] = {}

    # ---- which model ----
    @property
    def label(self) -> str:
        return str((self.models.get(self.model) or {}).get("label") or self.model)

    @property
    def vision(self) -> bool:
        return bool((self.models.get(self.model) or {}).get("vision"))

    def choices(self) -> list[dict[str, str]]:
        return [{"id": mid, "label": m["label"], "about": m.get("about", ""), "provider": "openrouter"}
                for mid, m in self.models.items()]

    # ---- the key ----
    def _key(self) -> str:
        try:
            if self.key_file and Path(self.key_file).is_file():
                key = Path(self.key_file).read_text(encoding="utf-8").strip()
                if key:
                    return key
        except OSError:
            pass
        return os.environ.get("OPENROUTER_API_KEY", "").strip()

    def available(self) -> bool:
        return bool(self._key())

    def account(self, key: str = "") -> dict[str, Any]:
        """Ask OpenRouter about a key (the saved one, or `key` before it is saved): free, nothing is generated.
        ok is True (accepted), False (refused) or None (couldn't ask). The key, and the shortened copy
        OpenRouter sends back, stay out of the answer."""
        key = key or self._key()
        if not key:
            return {"ok": False, "note": "There is no OpenRouter key on this PC yet."}
        try:
            r = self._http.get(f"{URL}/key", headers={"Authorization": f"Bearer {key}"}, timeout=10.0)
        except httpx.HTTPError as e:
            return {"ok": None, "note": f"Couldn't reach OpenRouter to check the key ({type(e).__name__})."}
        if r.status_code == 401:
            return {"ok": False, "note": "OpenRouter does not accept this key. Copy it again from openrouter.ai/keys."}
        if r.status_code >= 400:
            return {"ok": None, "note": f"OpenRouter answered {r.status_code} when asked about the key."}
        body = _json(r)
        d = (body.get("data") or {}) if isinstance(body, dict) else {}
        out: dict[str, Any] = {"ok": True, "note": "OpenRouter accepts the key."}
        for name, field in (("used", "usage"), ("limit", "limit"), ("left", "limit_remaining")):
            if isinstance(d.get(field), (int, float)):
                out[name] = float(d[field])
        if "left" in out:
            out["note"] += f" ${out['left']:.2f} of this key's limit is left."
        return out

    # ---- asking ----
    def chat(self, messages: list[dict[str, Any]], tools: list[ToolSpec]) -> BrainReply:
        payload, echoed = self._payload(messages, tools)
        try:
            data = self._post(payload)
        except Refused as e:
            if not (echoed and e.status in (400, 422)):
                raise
            # The provider would not take its own earlier reasoning back (it can refuse it once an earlier step
            # was shortened, as old page views are): the same request again without it.
            self._echo_refused[self.model] = self._echo_refused.get(self.model, 0) + 1
            log.warning("%s refused its earlier reasoning, sending the request without it: %s", self.model, e)
            data = self._post(self._payload(messages, tools, echo=False)[0])
        return self._reply(data)

    def _payload(self, messages: list[dict[str, Any]], tools: list[ToolSpec], echo: bool = True) -> tuple[dict[str, Any], bool]:
        echo = echo and self._echo_refused.get(self.model, 0) < GIVE_UP_ECHO
        echoed = False

        def own(step: dict[str, Any]) -> dict[str, Any]:
            """Reasoning this same model gave with a tool call goes back with it, unchanged: models that think
            before acting expect to find it there."""
            nonlocal echoed
            mine = (step.get("extra") or {}).get("openrouter") or {}
            kept = {k: mine[k] for k in ("reasoning_details", "reasoning") if mine.get(k)}
            if not echo or mine.get("model") != self.model or not kept:
                return {}
            echoed = True
            return kept

        m = self.models.get(self.model) or {}
        effort = "high" if self.think else (self.effort or m.get("effort") or "medium")
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": to_openai_messages(messages, self.vision, extra=own),
            "max_tokens": self.max_tokens,  # thinking counts toward it too
            "reasoning": {"effort": effort},
            "stream": False,
        }
        if tools:
            payload["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                                  "parameters": t.parameters}}
                                for t in tools[: self.tool_limit]]
        if self.provider:
            payload["provider"] = self.provider
        if self.model.startswith("anthropic/"):
            # Claude re-reads the instructions, tools and earlier steps at a fraction of the price when asked to
            # keep them (DeepSeek does that by itself).
            payload["cache_control"] = {"type": "ephemeral"}
        return payload, echoed

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        key = self._key()
        if not key:
            raise BrainError(self.not_connected)
        r = None
        for attempt in (0, 1):
            try:
                r = self._http.post(f"{URL}/chat/completions", json=payload, headers={"Authorization": f"Bearer {key}"})
            except httpx.HTTPError as e:
                raise BrainError(f"Can't reach OpenRouter ({type(e).__name__}). Is the internet connection up?") from e
            if r.status_code not in RETRY or attempt:
                break
            self._sleep(2.0)
        data = _json(r)
        err = data.get("error") if isinstance(data, dict) else None
        if r.status_code >= 400 or err or not isinstance(data, dict):
            raise _refusal(r.status_code, err, r.text, self.model)
        return data

    def _reply(self, data: dict[str, Any]) -> BrainReply:
        choice = (data.get("choices") or [{}])[0] or {}
        if choice.get("error"):  # the provider failed after OpenRouter had accepted the request
            raise _refusal(200, choice["error"], "", self.model)
        reply = parse_openai_reply(data)
        u = data.get("usage") or {}
        d = u.get("prompt_tokens_details") or {}
        read, written = int(d.get("cached_tokens") or 0), int(d.get("cache_write_tokens") or 0)
        usage: dict[str, Any] = {"model": self.model, "cloud": True, "out": int(u.get("completion_tokens") or 0),
                                 "in": max(0, int(u.get("prompt_tokens") or 0) - read - written),
                                 "cache_read": read, "cache_write": written}
        if isinstance(u.get("cost"), (int, float)):
            usage["cost"] = float(u["cost"])  # what OpenRouter charged, in dollars: better than any price list here
        reply.usage = usage
        msg = choice.get("message") or {}
        # The model's reasoning, as OpenRouter passes it on: its own blocks, or plain text where a provider has
        # only that. It is kept with a tool-call step alone, which is where it has to be handed back.
        thought = ({"reasoning_details": msg["reasoning_details"]} if msg.get("reasoning_details")
                   else {"reasoning": msg["reasoning"]} if msg.get("reasoning") else {})
        if reply.tool_calls and thought:
            reply.extra = {"openrouter": {"model": self.model, **thought}}
        if not reply.text and not reply.tool_calls:
            why = choice.get("finish_reason") or choice.get("native_finish_reason") or ""
            if why == "length":
                raise BrainError(f"{self.label} used up its answer length before answering. Raise "
                                 "brain.openrouter.max_tokens in config.yaml.")
            if why == "content_filter":
                reply.text = f"{self.label} declined to help with that one."
        return reply

    # ---- the check ----
    def test(self, model: str | None = None) -> dict[str, Any]:
        """A real round trip on one model (python -m jarvis --check-openrouter): ask something that needs a tool,
        hand the tool's answer back, read the final answer. Up to three tiny requests; they cost real money,
        well under a cent on the cheap models. Nothing of the user's is sent, only the made-up question below."""
        was = self.model
        if model:
            self.model = model
        out: dict[str, Any] = {"model": self.model, "label": self.label, "ok": False, "steps": [], "cost": 0.0}
        began = time.monotonic()

        def ask(messages: list[dict[str, Any]]) -> BrainReply:
            reply = self.chat(messages, [PROBE])
            out["cost"] += float((reply.usage or {}).get("cost") or 0)
            return reply

        try:
            start = [{"role": "system", "content": "You are being tested. Use the tool for weather questions, then "
                                                   "answer in one short sentence."},
                     {"role": "user", "content": "What is the weather in Reykjavik right now?"}]
            first = ask(start)
            call = next((c for c in first.tool_calls if c.name == PROBE.name), None)
            if call is None:
                out["error"] = "It answered without calling the tool: " + (first.text[:120] or "(nothing)")
                return out
            out["steps"].append("called the tool")
            step: dict[str, Any] = {"role": "assistant", "content": first.text, "tool_calls": first.tool_calls}
            if first.extra:
                step["extra"] = first.extra
            result = {"role": "tool", "name": call.name, "tool_call_id": call.id, "content": "Reykjavik: 4 C, light rain."}
            refused = self._echo_refused.get(self.model, 0)
            second = ask([*start, step, result])
            if not re.search(r"4|four|rain", second.text, re.I):
                out["error"] = "It did not use the tool's answer: " + (second.text[:120] or "(nothing)")
                return out
            out["steps"].append("used the tool's answer")
            out["answer"] = second.text[:160]
            out["ok"] = True
            if not first.extra:
                out["reasoning"] = "none came back, so there is none to return"
            elif self._echo_refused.get(self.model, 0) > refused:
                out["reasoning"] = "refused when sent back; works without it"
            else:
                out["reasoning"] = "sent back and accepted"
                try:  # and the way JARVIS falls back to, should a provider ever refuse it
                    plain = ask([*start, {k: v for k, v in step.items() if k != "extra"}, result])
                    out["reasoning"] += ("; also works without it" if plain.text or plain.tool_calls
                                         else "; without it the answer came back empty")
                except BrainError as e:
                    out["reasoning"] += f"; without it: {str(e)[:160]}"
        except BrainError as e:
            out["error"] = str(e)
        finally:
            self.model = was
            out["seconds"] = round(time.monotonic() - began, 1)
        return out

    def listed(self, maker: str) -> list[str]:
        """Model ids OpenRouter lists for one maker right now (its public list, no key needed): what to pick
        from when a ready-made id has been renamed or withdrawn."""
        try:
            r = self._http.get(f"{URL}/models", timeout=20.0)
            data = _json(r).get("data") or []
            return sorted(str(m.get("id")) for m in data if str(m.get("id", "")).startswith(maker.rstrip("/") + "/"))
        except Exception:
            return []


def _json(r: httpx.Response) -> Any:
    try:
        return r.json()
    except ValueError:
        return {}


def _refusal(status: int, err: Any, body: str, model: str) -> Refused:
    """What went wrong, in words the user can act on. OpenRouter's errors are {"error": {code, message, metadata}}."""
    err = err if isinstance(err, dict) else {}
    code = err.get("code")
    status = int(code) if isinstance(code, int) or (isinstance(code, str) and code.isdigit()) else status
    said = str(err.get("message") or body or "").strip()[:300]
    raw = (err.get("metadata") or {}).get("raw") if isinstance(err.get("metadata"), dict) else None
    if raw and str(raw)[:200] not in said:
        said = f"{said} ({str(raw)[:200]})"
    if status == 401:
        text = "OpenRouter refused the key. Paste it again on the dashboard (Brain, with an OpenRouter model picked)."
    elif status == 402:
        text = ("the OpenRouter account has no credit left, or this key's spending limit is used up. "
                "Add credit at openrouter.ai/settings/credits.")
    elif status == 403:
        text = f"OpenRouter blocked the request (a spending limit or a guardrail on the key or account): {said}"
    elif status == 404:
        text = (f"OpenRouter has nowhere to send {model}: {said.rstrip('.')}. If it speaks of a data policy, allow the model's "
                "providers at openrouter.ai/settings/privacy; if the model was renamed, list the new id under "
                "brain.openrouter.models in config.yaml.")
    elif status == 429:
        text = f"OpenRouter is turning requests away for now (too many, or the provider is busy): {said}"
    else:
        text = f"OpenRouter error {status}: {said}"
    return Refused(text, status)
