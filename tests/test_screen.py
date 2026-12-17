"""Desktop clicks on pay buttons ask first: the last Snapshot of the desktop plug-in names the control a
click lands on. Also: plug-in answers sent as a JSON list come out as plain text, and long plug-in
descriptions can be cut short for the local brain."""

from __future__ import annotations

import sys
import time

import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import Guard, ToolContext, build_registry
from jarvis.tools import mcp_client, screen

pytest.importorskip("mcp")

SNAPSHOT = """Cursor Position: (10,10)
Focused Window: Shop - Checkout
UI Tree:
│   ├── [#12] (212,240) menu item "File"  [action: click]
│   ├── [#13] (866,240) button "Bold (Ctrl+B)"  [action: click]  [toggle:off]
│   ├── [#21] (700,610) button "Buy now"  [action: click]
│   ├── [#22] (820,610) button "Плати с карта"  [action: click]
│   └── [#32] (902,554) document "Text editor"  [action: scroll]  [focused]  [value:"he said \\"pay\\" later"]"""

SERVER = r'''
import json
from mcp.server.mcpserver import MCPServer

server = MCPServer("desk")
SNAP = %r

@server.tool(description="Take a snapshot of the desktop. " + "It lists every control with its label and position. " * 12)
def Snapshot(use_vision: bool = False) -> str:
    return json.dumps([SNAP])

@server.tool(description="Click a control by its label or at a position.")
def Click(label: int | None = None, loc: list[int] | None = None, button: str = "left") -> str:
    return f"clicked {label or loc}"

server.run("stdio")
''' % SNAPSHOT


@pytest.fixture(scope="module")
def desk(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("desk")
    script = tmp / "server.py"
    script.write_text(SERVER, encoding="utf-8")
    cfg = {**DEFAULTS, "mcp": {"servers": [{"name": "desktop", "command": sys.executable, "args": [str(script)],
                                            "trust": ["Snapshot", "Click"], "max_description": 120}]}}
    reg = build_registry(cfg)
    ws = tmp / "ws"
    ws.mkdir()
    ctx = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp / "data", cfg=cfg)
    asked: list[str] = []
    guard = Guard(ctx, lambda s: asked.append(s) or False, tmp / "data" / "actions.jsonl",
                  auto_approve=set(DEFAULTS["tools"]["auto_approve"]))
    yield reg, guard, asked
    screen.forget()
    if reg.mcp:
        reg.mcp.close()


def test_snapshot_comes_out_as_plain_text_and_is_remembered(desk):
    reg, guard, asked = desk
    out = guard.run(reg.get("desktop__Snapshot"), {})
    assert out.startswith("Cursor Position: (10,10)\nFocused Window") and "[#21] (700,610) button \"Buy now\"" in out
    assert screen.by_label(21)["name"] == "Buy now" and screen.by_label("#13")["role"] == "button"
    assert screen.by_label(32)["name"] == 'Text editor'
    assert len(reg.get("desktop__Snapshot").description) <= 140  # "[desktop plug-in] " + at most 120


def test_click_on_a_pay_button_asks_even_when_trusted(desk):
    reg, guard, asked = desk
    guard.run(reg.get("desktop__Snapshot"), {})
    click = reg.get("desktop__Click")
    assert guard.run(click, {"label": 13}) == "clicked 13" and asked == []
    out = guard.run(click, {"label": 21})
    assert out.startswith("DENIED") and asked[-1].endswith(': the "Buy now" button')
    assert guard.run(click, {"loc": [818, 606]}).startswith("DENIED") and "Плати с карта" in asked[-1]
    assert guard.run(click, {"loc": [212, 240]}) == "clicked [212, 240]"
    # mouse_click is auto-approved, but not onto a pay button
    assert guard.run(reg.get("mouse_click"), {"x": 702, "y": 612}).startswith("DENIED")
    assert len(asked) == 3


def test_an_old_snapshot_says_nothing(desk, monkeypatch):
    reg, guard, asked = desk
    screen.remember(SNAPSHOT)
    assert screen.pay_target("desktop__Click", {"label": 21}) == "Buy now"
    later = time.time() + screen.MAX_AGE + 1
    monkeypatch.setattr(screen.time, "time", lambda: later)
    assert screen.pay_target("desktop__Click", {"label": 21}) is None
    assert screen.pay_target("mouse_click", {"x": 700, "y": 610}) is None


def test_unwrap_and_brief():
    assert mcp_client._unwrap('["a\\nb", "c"]') == "a\nb\nc"
    assert mcp_client._unwrap("[not json") == "[not json"
    assert mcp_client._unwrap("[1, 2]") == "[1, 2]"
    text = "First sentence here. Second sentence is longer than the first one. Third."
    assert mcp_client._brief(text, 50) == "First sentence here."
    assert mcp_client._brief(text, 0) == text
    schema = {"type": "object", "properties": {"x": {"type": "string", "description": "word " * 100}}}
    assert len(mcp_client._brief_schema(schema, 300)["properties"]["x"]["description"]) <= 104
