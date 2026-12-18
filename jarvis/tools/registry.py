"""Tool registry: every PC action JARVIS can take is a Tool with a risk level."""

from __future__ import annotations

import platform
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from ..brain.base import ToolSpec


class Risk(str, Enum):
    SAFE = "safe"  # read-only or trivially reversible: runs without asking
    CONFIRM = "confirm"  # destructive, irreversible, or outward-facing: asks you first


@dataclass
class ToolContext:
    workspace: Path
    allowed_roots: list[Path]
    data_dir: Path
    cfg: dict
    memory: Any = None
    web_seen: bool = False  # True once a web page, email or plug-in output was read in this conversation (guard.py asks more)
    image: dict | None = None  # a picture the last tool took (tools/pictures.py), shown to a brain that can see
    last_photo: dict | None = None  # the most recent photo the user attached in chat, for edit_picture to work on
    request: str = ""  # the user's own words for the current request (rules may only come from these)
    stopped: Callable[[], bool] | None = None  # True once the user pressed Stop: long jobs (video, pictures) end early
    is_windows: bool = field(default_factory=lambda: platform.system() == "Windows")

    def resolve(self, path: str) -> Path:
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = self.workspace / p
        return p.resolve()

    def inside_roots(self, p: Path) -> bool:
        for root in self.allowed_roots:
            try:
                p.resolve().relative_to(root.resolve())
                return True
            except ValueError:
                continue
        return False


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    func: Callable[..., str]
    risk: Risk = Risk.SAFE
    # Optional: decide the risk from the actual arguments (e.g. reading outside your folders).
    risk_fn: Callable[[dict, ToolContext], Risk] | None = None
    # Optional: one human sentence describing the action, shown when asking you.
    describe: Callable[[dict], str] | None = None
    # Tools that can never be auto-approved from config.
    never_auto: bool = False
    # When this tool asks, the yes must be the user's own: the model's safety check (tools.safety)
    # never answers for them. For a yes that hands out a lasting permission (a target authorised for
    # the security lab, a lesson kept as a standing rule).
    ask_user: bool = False

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.parameters)

    def risk_for(self, args: dict, ctx: ToolContext) -> Risk:
        return self.risk_fn(args, ctx) if self.risk_fn else self.risk

    def summary(self, args: dict) -> str:
        if self.describe:
            try:
                return self.describe(args)
            except Exception:
                pass
        return f"{self.name}({', '.join(f'{k}={v!r}' for k, v in args.items())})"


def params(required: list[str] | None = None, **props: dict) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


class Registry:
    def __init__(self) -> None:
        self.tools: dict[str, Tool] = {}
        self.mcp = None  # the MCP connection hub, when plug-ins are configured

    def add(self, tool: Tool) -> None:
        self.tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self.tools.get(name)

    def specs(self) -> list[ToolSpec]:
        return [t.spec() for t in self.tools.values()]
