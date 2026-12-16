"""The agent loop: memory in, brain thinks, tools act (through the guard), memory out."""

from __future__ import annotations

import datetime as dt
import json
import logging
import platform
from typing import Any, Callable

from .brain import Brain, BrainError
from .memory import Memory
from .tools import Guard, Registry, ToolContext

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are {assistant}, a personal assistant running on your user's own {os} PC. Address the user as "{user}".
Speak like a calm, capable British butler-engineer: brief, precise, a little dry wit. Answer in English unless the user writes in another language.

How you work:
- You can act on this PC through tools. Use them whenever an action or fresh information is needed; don't just describe what you would do.
- Never claim you did something unless a tool result says it succeeded.
- Some actions need the user's confirmation; the system asks them for you. If a result says DENIED or BLOCKED, accept it, say so plainly, and do not try a workaround.
- Relative file paths are inside the workspace folder: {workspace}
- When the user tells you a lasting preference or fact about themselves, save it with the remember tool.
- Keep spoken replies short (1-3 sentences) unless asked for detail.
- Each user message may start with a [context] block (current time, relevant memories). Use it; never mention it."""


class Agent:
    def __init__(self, brain: Brain, memory: Memory, registry: Registry, guard: Guard, ctx: ToolContext,
                 cfg: dict, cloud: Brain | None = None, on_tool: Callable[[str, str], None] | None = None):
        self.brain = brain
        self.cloud = cloud
        self.memory = memory
        self.registry = registry
        self.guard = guard
        self.ctx = ctx
        self.cfg = cfg
        self.history: list[dict[str, Any]] = []
        self.max_rounds = int(cfg.get("tools", {}).get("max_rounds", 8))
        self.max_history = int(cfg.get("history_messages", 30))
        self.on_tool = on_tool or (lambda name, summary: None)

    def _system(self) -> str:
        # Static on purpose: model servers cache this prefix (system + tools), so turns stay fast.
        return SYSTEM_PROMPT.format(
            assistant=self.cfg["assistant"]["name"], user=self.cfg["user"]["name"], os=platform.system(),
            workspace=self.ctx.workspace,
        )

    def _context(self, query: str) -> str:
        limit = int(self.cfg.get("memory", {}).get("recall_limit", 5))
        try:
            mems = self.memory.recall(query, limit=limit)
        except Exception as e:
            log.warning("recall failed: %s", e)
            mems = []
        lines = [f"Now: {dt.datetime.now().strftime('%A %d %B %Y, %H:%M')}"]
        if mems:
            lines.append("Relevant memories:")
            lines += [f"- {m}" for m in mems]
        return "[context]\n" + "\n".join(lines) + "\n[/context]\n\n"

    def _trim(self) -> None:
        """Keep the last N messages, cutting only at a user message so tool calls stay paired."""
        if len(self.history) <= self.max_history:
            return
        cut = len(self.history) - self.max_history
        while cut < len(self.history) and self.history[cut]["role"] != "user":
            cut += 1
        self.history = self.history[cut:]

    def ask(self, text: str, use_cloud: bool = False) -> str:
        brain = self.cloud if (use_cloud and self.cloud) else self.brain
        if use_cloud and not self.cloud:
            return "The cloud brain is off. Turn it on in config.yaml (brain.cloud.enabled) and set ANTHROPIC_API_KEY."

        self.history.append({"role": "user", "content": text})
        self.memory.record("user", text)
        system = {"role": "system", "content": self._system()}
        tools = self.registry.specs()
        # Time and memories ride on the newest user message only, so the cached prefix stays valid.
        turn_start = len(self.history) - 1
        context = self._context(text)

        answer = ""
        for _ in range(self.max_rounds):
            msgs = [system, *self.history]
            msgs[turn_start + 1] = {"role": "user", "content": context + text}
            try:
                reply = brain.chat(msgs, tools)
            except BrainError as e:
                answer = f"My brain is offline: {e}"
                break
            if not reply.tool_calls:
                answer = reply.text or "(no answer)"
                self.history.append({"role": "assistant", "content": answer})
                break
            self.history.append({"role": "assistant", "content": reply.text, "tool_calls": reply.tool_calls})
            for call in reply.tool_calls:
                tool = self.registry.get(call.name)
                if tool is None:
                    result = f"ERROR: there is no tool called {call.name}."
                else:
                    self.on_tool(call.name, tool.summary(call.arguments))
                    result = self.guard.run(tool, call.arguments)
                if len(result) > 4000:
                    result = result[:4000] + "\n...[truncated]"
                self.history.append({"role": "tool", "name": call.name, "tool_call_id": call.id, "content": result})
        else:
            answer = "I stopped after too many steps. Tell me how you'd like to continue."
            self.history.append({"role": "assistant", "content": answer})

        self.memory.record("assistant", answer)
        self._trim()
        return answer

    def reset(self) -> None:
        self.memory.commit()
        self.history.clear()


def history_json(agent: Agent) -> str:
    return json.dumps(agent.history, default=lambda o: o.__dict__, indent=2, ensure_ascii=False)
