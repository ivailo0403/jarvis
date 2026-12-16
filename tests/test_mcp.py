"""The plug-in connector against a real MCP server started over stdin/stdout."""

from __future__ import annotations

import sys

import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import Guard, ToolContext, build_registry

pytest.importorskip("mcp")

SERVER = r'''
import base64, io
from mcp.server.mcpserver import MCPServer, Image
from mcp_types import ToolAnnotations
from PIL import Image as PILImage

server = MCPServer("demo")

@server.tool(description="Add two numbers.")
def add(a: int, b: int) -> str:
    return str(a + b)

@server.tool(description="Delete a note.", annotations=ToolAnnotations(destructive_hint=True))
def wipe_note(title: str) -> str:
    return f"wiped {title}"

@server.tool(description="Remove a tag.")
def remove_tag(tag: str) -> str:
    return f"removed {tag}"

@server.tool(description="A small picture.")
def swatch() -> Image:
    buf = io.BytesIO()
    PILImage.new("RGB", (64, 32), (0, 128, 255)).save(buf, "PNG")
    return Image(data=buf.getvalue(), format="png")

@server.tool(description="Always fails.")
def broken() -> str:
    raise ValueError("the printer is on fire")

server.run("stdio")
'''


@pytest.fixture(scope="module")
def plugins(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("mcp")
    script = tmp / "server.py"
    script.write_text(SERVER)
    cfg = {**DEFAULTS, "mcp": {"servers": [{"name": "demo", "command": sys.executable, "args": [str(script)]},
                                           {"name": "ghost", "command": str(tmp / "missing.exe"), "startup_timeout": 5}]}}
    reg = build_registry(cfg)
    ws = tmp / "ws"
    ws.mkdir()
    ctx = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp / "data", cfg=cfg)
    asked: list[str] = []
    guard = Guard(ctx, lambda s: asked.append(s) or False, tmp / "data" / "actions.jsonl")
    yield reg, ctx, guard, asked
    if reg.mcp:
        reg.mcp.close()


def test_plugin_tools_are_added_and_work(plugins):
    reg, ctx, guard, asked = plugins
    names = {n for n in reg.tools if n.startswith("demo__")}
    assert names == {"demo__add", "demo__wipe_note", "demo__remove_tag", "demo__swatch", "demo__broken"}
    assert not any(n.startswith("ghost__") for n in reg.tools)  # a server that won't start is skipped
    t = reg.get("demo__add")
    assert t.description.startswith("[demo plug-in] Add two numbers.") and "a" in t.parameters["properties"]
    assert guard.run(t, {"a": 2, "b": 40}) == "42" and asked == []


def test_destructive_plugin_tools_ask_first(plugins):
    reg, ctx, guard, asked = plugins
    assert guard.run(reg.get("demo__wipe_note"), {"title": "x"}).startswith("DENIED")
    assert guard.run(reg.get("demo__remove_tag"), {"tag": "x"}).startswith("DENIED")
    assert len(asked) == 2


def test_plugin_pictures_and_errors(plugins):
    reg, ctx, guard, asked = plugins
    assert guard.run(reg.get("demo__swatch"), {}) == "[a picture is attached]"
    pic, ctx.image = ctx.image, None
    assert pic["width"] == 64 and pic["media_type"] == "image/jpeg"
    out = guard.run(reg.get("demo__broken"), {})
    assert out.startswith("ERROR") and "broken" in out  # the server keeps its crash details to itself
