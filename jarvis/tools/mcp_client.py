"""Plug-in connector: use tools from MCP servers (the same plug-ins Claude and other assistants use).

List servers in config.yaml under `mcp: servers:`. Each is a program JARVIS starts (command +
args, talking over stdin/stdout) or a URL (Streamable HTTP). At start-up JARVIS connects, reads
their tool lists and adds each tool as `<server>__<tool>`. Calls go through the same guard as
every other tool: a tool marked as destructive, or named like delete/remove/uninstall, asks
first; everything else runs on your word. Pictures a tool returns are shown to a brain that can
see. A server that doesn't start in time is skipped, with a note in the log.

Needs the `mcp` package (pip install -r requirements-mcp.txt).
"""

from __future__ import annotations

import asyncio
import atexit
import base64
import logging
import os
import re
import threading
from contextlib import AsyncExitStack
from typing import Any

from .registry import Registry, Risk, Tool, ToolContext

log = logging.getLogger(__name__)

DESTRUCTIVE_NAME = re.compile(r"(^|[_\-.])(delete|remove|rm|drop|destroy|purge|erase|wipe|uninstall|trash)([_\-.]|$)", re.I)


def _safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_")[:40] or "server"


class Hub:
    """One background event loop that keeps every MCP connection open."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="mcp", daemon=True)
        self.thread.start()
        self.stack = AsyncExitStack()
        self.clients: dict[str, Any] = {}
        atexit.register(self.close)

    def run(self, coro, timeout: float):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    async def _connect(self, name: str, server: dict) -> list[Any]:
        from mcp import Client, StdioServerParameters

        if server.get("url"):
            target: Any = server["url"]
        else:
            env = {**os.environ, **{k: str(v) for k, v in (server.get("env") or {}).items()}}
            target = StdioServerParameters(command=server["command"], args=[str(a) for a in server.get("args") or []],
                                           env=env, cwd=server.get("cwd"))
        client = Client(target, read_timeout_seconds=float(server.get("timeout", 120)))
        await self.stack.enter_async_context(client)
        self.clients[name] = client
        tools, cursor = [], None
        while True:
            page = await client.list_tools(cursor=cursor)
            tools += page.tools
            cursor = page.next_cursor
            if not cursor:
                return tools

    def connect(self, name: str, server: dict, timeout: float) -> list[Any]:
        return self.run(self._connect(name, server), timeout)

    def call(self, name: str, tool: str, args: dict, timeout: float):
        return self.run(self.clients[name].call_tool(tool, args), timeout)

    def close(self) -> None:
        if self.loop.is_closed():
            return
        try:
            self.run(self.stack.aclose(), 10)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)


def _risk_for(spec: Any, server: dict):
    ann = getattr(spec, "annotations", None)
    read_only = bool(getattr(ann, "read_only_hint", False))
    marked = getattr(ann, "destructive_hint", None) is True
    ask = set(server.get("ask") or [])
    never = set(server.get("trust") or [])

    def risk(a: dict, ctx: ToolContext) -> Risk:
        if spec.name in never:
            return Risk.SAFE
        if spec.name in ask or (not read_only and (marked or DESTRUCTIVE_NAME.search(spec.name))):
            return Risk.CONFIRM
        return Risk.SAFE

    return risk


def _unwrap(text: str) -> str:
    """Some servers send their answer as a JSON list of strings (newlines escaped): make it plain text."""
    t = (text or "").strip()
    if t.startswith("[") and t.endswith("]"):
        import json

        try:
            items = json.loads(t)
        except ValueError:
            return text
        if isinstance(items, list) and items and all(isinstance(i, str) for i in items):
            return "\n".join(items)
    return text


def _brief(text: str, limit: int) -> str:
    """Cut a long description to whole sentences within `limit` characters (a small local model
    reads every tool's description on every request)."""
    text = re.sub(r"\s+", " ", text).strip()
    if not limit or len(text) <= limit:
        return text
    cut = text[:limit]
    end = cut.rfind(". ")
    return cut[: end + 1] if end > limit // 3 else cut.rsplit(" ", 1)[0] + "..."


def _brief_schema(schema: Any, limit: int) -> Any:
    if not limit or not isinstance(schema, dict):
        return schema
    out = {}
    for k, v in schema.items():
        if k == "description" and isinstance(v, str):
            out[k] = _brief(v, max(80, limit // 3))
        elif isinstance(v, dict):
            out[k] = _brief_schema(v, limit)
        elif isinstance(v, list):
            out[k] = [_brief_schema(i, limit) for i in v]
        else:
            out[k] = v
    return out


def _result_text(result: Any, ctx: ToolContext) -> str:
    parts: list[str] = []
    for c in getattr(result, "content", None) or []:
        kind = getattr(c, "type", "")
        if kind == "text":
            parts.append(_unwrap(c.text))
        elif kind == "image":
            try:
                from .pictures import from_bytes

                ctx.image = from_bytes(base64.b64decode(c.data))
                parts.append("[a picture is attached]")
            except Exception as e:
                parts.append(f"[a picture came back but couldn't be read: {e}]")
        elif kind == "resource":
            res = getattr(c, "resource", None)
            parts.append(getattr(res, "text", None) or f"[resource {getattr(res, 'uri', '')}]")
        else:
            parts.append(f"[{kind or 'unknown'} content]")
    if not parts and getattr(result, "structured_content", None) is not None:
        import json

        parts.append(json.dumps(result.structured_content, ensure_ascii=False)[:4000])
    text = "\n".join(parts).strip() or "(the tool returned nothing)"
    return ("ERROR: " + text) if getattr(result, "is_error", False) else text


def register(reg: Registry, cfg: dict, hub: Hub | None = None) -> Hub | None:
    servers = (cfg.get("mcp") or {}).get("servers") or []
    if not servers:
        return None
    try:
        import mcp  # noqa: F401
    except ImportError:
        log.warning("MCP servers are configured but the mcp package isn't installed (requirements-mcp.txt)")
        return None
    hub = hub or Hub()
    for server in servers:
        name = _safe_name(server.get("name") or server.get("command") or server.get("url") or "server")
        if server.get("enabled") is False:
            continue
        try:
            specs = hub.connect(name, server, float(server.get("startup_timeout", 30)))
        except Exception as e:
            log.warning("MCP server %s didn't start: %s", name, e)
            continue
        allow = set(server.get("tools") or [])  # empty = all of them
        timeout = float(server.get("timeout", 120))
        for spec in specs:
            if allow and spec.name not in allow:
                continue

            def call(ctx: ToolContext, _server=name, _tool=spec.name, **args) -> str:
                ctx.web_seen = True  # a plug-in can return text from anywhere (a screen, a site): PC actions ask from now on
                try:
                    text = _result_text(hub.call(_server, _tool, args, timeout + 5), ctx)
                except Exception as e:
                    return f"ERROR: {type(e).__name__}: {e}"
                if _tool == "Snapshot":  # remember the controls, so a click on a pay button asks first
                    from . import screen

                    screen.remember(text)
                return text

            limit = int(server.get("max_description") or 0)
            schema = _brief_schema(getattr(spec, "input_schema", None) or {"type": "object", "properties": {}}, limit)
            desc = _brief((getattr(spec, "description", None) or getattr(spec, "title", None) or spec.name).strip(), limit)
            reg.add(Tool(f"{name}__{_safe_name(spec.name)}"[:64], f"[{name} plug-in] {desc}"[:1000], schema, call,
                         risk_fn=_risk_for(spec, server),
                         describe=lambda a, _s=name, _t=spec.name: f"{_s}: {_t} {str(a)[:80]}"))
    return hub
