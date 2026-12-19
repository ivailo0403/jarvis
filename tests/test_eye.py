"""Jarvis Eye (tools/eye.py): finding it, connecting its tools, the links it opens, and never touching a stranger."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import ToolContext, build_registry
from jarvis.tools import eye as E


def fake_eye(root: Path, installed: bool = True) -> Path:
    eye = root / "jarvis-eye"
    (eye / "server" / "mcp").mkdir(parents=True)
    (eye / "package.json").write_text("{}", encoding="utf-8")
    (eye / "server" / "mcp" / "stdio.js").write_text("", encoding="utf-8")
    if installed:
        (eye / "node_modules" / "vite" / "bin").mkdir(parents=True)
        (eye / "node_modules" / "vite" / "bin" / "vite.js").write_text("", encoding="utf-8")
    return eye


@pytest.fixture
def setup(tmp_path: Path):
    eye = fake_eye(tmp_path)
    node = tmp_path / "node.exe"
    node.write_text("", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "data").mkdir()
    cfg = {**DEFAULTS, "eye": {**DEFAULTS["eye"], "folder": str(eye), "node": str(node)}}
    ctx = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=cfg)
    return ctx, eye, node


def test_not_found_means_no_tools_and_a_plain_answer(tmp_path):
    cfg = {**DEFAULTS}
    assert E.folder(cfg) is None  # the tests never look next to the repository
    assert E.mcp_server(cfg) is None and E.servers(cfg) == []
    ctx = ToolContext(workspace=tmp_path, allowed_roots=[tmp_path], data_dir=tmp_path, cfg=cfg)
    assert E.start(ctx).startswith("ERROR: Jarvis Eye isn't on this PC")
    assert E.stop(ctx) == "Jarvis Eye isn't running."


def test_the_eye_plug_in_gets_only_the_chosen_tools(setup):
    ctx, eye, node = setup
    s = E.mcp_server(ctx.cfg)
    assert s["name"] == "eye" and s["command"] == str(node) and s["cwd"] == str(eye)
    assert s["args"] == [str(eye / "server" / "mcp" / "stdio.js"), "--api-base", "http://localhost:4173"]
    assert "history_departures_arrivals" in s["tools"] and "find_aircraft" in s["tools"]
    # Bulgaria's quakes, air and fires come from JARVIS's own tools; number-plate cameras and military sites stay out
    assert not {"get_earthquakes", "get_air_quality", "get_active_fires", "find_alpr_cameras",
                "find_military_installations"} & set(s["tools"])
    ctx.cfg["eye"]["tools"] = ["find_vessel"]
    assert E.mcp_server(ctx.cfg)["tools"] == ["find_vessel"]


def test_own_entry_off_switch_and_missing_packages(setup, tmp_path):
    ctx, eye, _ = setup
    own = {"name": "Eye", "command": "x"}
    cfg = {**ctx.cfg, "mcp": {"servers": [own]}}
    assert E.mcp_server(cfg) is None and E.servers(cfg) == [own]  # the user's own entry wins
    assert E.mcp_server({**ctx.cfg, "eye": {**ctx.cfg["eye"], "enabled": False}}) is None
    bare = fake_eye(tmp_path / "other", installed=False)
    cfg = {**ctx.cfg, "eye": {**ctx.cfg["eye"], "folder": str(bare)}}
    assert not E.installed(cfg) and E.mcp_server(cfg) is None
    ctx.cfg = cfg
    assert "eye_setup" in E.start(ctx)


def test_registry_hands_the_eye_to_the_plug_in_connector(setup, monkeypatch):
    ctx, _, _ = setup
    from jarvis.tools import mcp_client

    seen = {}
    monkeypatch.setattr(mcp_client, "register", lambda reg, cfg: seen.setdefault("servers", cfg["mcp"]["servers"]))
    reg = build_registry(ctx.cfg)
    assert {"eye_open", "eye_start", "eye_stop", "eye_status", "eye_setup"} <= set(reg.tools)
    assert [s["name"] for s in seen["servers"]] == ["eye"]
    assert reg.tools["eye_setup"].risk.value == "confirm" and reg.tools["eye_start"].risk.value == "safe"
    seen.clear()
    off = build_registry({**ctx.cfg, "tools": {"disabled": ["eye"]}})
    assert "eye_open" not in off.tools and not seen


def test_links_fly_to_a_place(setup, monkeypatch):
    ctx, _, _ = setup
    monkeypatch.setattr(E, "running", lambda cfg, timeout=1.5: True)
    assert E.view_url(ctx.cfg) == "http://localhost:4173/"
    assert E.view_url(ctx.cfg, 42.5, 27.4, 5000, embed=True) == \
        "http://localhost:4173/?embed=1#v=2&lat=42.5000&lon=27.4000&alt=5000&pitch=-45"
    out = E.open_eye(ctx, "Varna", 10, browser=False)
    assert out.startswith("Jarvis Eye over Varna: http://localhost:4173/?embed=1#v=2&lat=43.2140&lon=27.9150&alt=10000")
    opened = []
    import webbrowser

    monkeypatch.setattr(webbrowser, "open", opened.append)
    assert E.open_eye(ctx).startswith("Opened Jarvis Eye.") and opened == ["http://localhost:4173/"]
    from jarvis.tools import briefing

    monkeypatch.setattr(briefing, "place", lambda name: (_ for _ in ()).throw(briefing.WeatherError("no")))
    assert E.open_eye(ctx, "Nowhereville").startswith("ERROR: I couldn't find")


def test_stop_never_touches_a_reused_process_id(setup, monkeypatch):
    ctx, _, _ = setup
    monkeypatch.setattr(E, "running", lambda cfg, timeout=1.5: False)
    pytest.importorskip("psutil")
    state = Path(ctx.data_dir) / "eye" / "process.json"
    state.parent.mkdir(parents=True)
    # This test's own process, but started at another time: Windows gave the number to someone else
    state.write_text(json.dumps({"pid": os.getpid(), "created": 1.0}), encoding="utf-8")
    assert E._ours(ctx) is None
    assert E.stop(ctx) == "Jarvis Eye isn't running." and state.exists()


def test_status_for_the_screen(setup, monkeypatch):
    ctx, eye, _ = setup
    monkeypatch.setattr(E, "running", lambda cfg, timeout=1.5: False)
    d = E.status(ctx)
    assert d["folder"] == str(eye) and d["installed"] and not d["running"] and d["connected"]
    assert d["embed"] == "http://localhost:4173/?embed=1" and d["history"] is True
    assert "installed, not running" in E.eye_status(ctx)
