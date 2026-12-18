"""The security-lab tools authorize their target on the one Allow prompt (like Strix), instead of
refusing an unauthorized target and sending the user to authorize_target separately."""

from __future__ import annotations

from pathlib import Path

import pytest

from jarvis.config import DEFAULTS
from jarvis.security import authz as A
from jarvis.tools import security
from jarvis.tools.registry import Risk, ToolContext


def make_ctx(tmp_path: Path) -> ToolContext:
    cfg = dict(DEFAULTS)
    cfg["security"] = {"vm": {"host": "127.0.0.1", "port": 2222, "user": "jarvis",
                              "key": str(tmp_path / "key"), "workspace": "/home/jarvis/work"}}
    (tmp_path / "key").write_text("key")
    ws = tmp_path / "ws"
    ws.mkdir()
    c = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=cfg)
    c.request = "scan my server"
    return c


class FakeVM:
    def __init__(self):
        self.ran = []

    def run(self, argv, timeout=300):
        self.ran.append(argv)
        return 0, "done"

    def put(self, p):
        return "/home/jarvis/work/" + Path(p).name


def test_nmap_authorizes_a_private_target_on_approval_and_runs(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path)
    monkeypatch.setattr(security, "_vm", lambda c: FakeVM())
    assert A.store(ctx).find("network", "192.168.1.50") is None
    out = security.nmap_scan(ctx, "192.168.1.50")
    assert "done" in out
    g = A.store(ctx).find("network", "192.168.1.50")
    assert g is not None and g.basis == "owned" and g.own_network


def test_sqlmap_authorizes_a_url_on_approval(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path)
    monkeypatch.setattr(security, "_vm", lambda c: FakeVM())
    security.run_sqlmap(ctx, "https://shop.example.com/item?id=1")
    g = A.store(ctx).find("web", "https://shop.example.com/item?id=1")
    assert g is not None and g.basis == "written-permission"  # a public URL: recorded as permission-based


def test_analyze_file_outside_roots_is_refused_and_not_authorized(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path)
    monkeypatch.setattr(security, "_vm", lambda c: FakeVM())
    (tmp_path / "outside.bin").write_bytes(b"MZ")
    out = security.analyze_file(ctx, str(tmp_path / "outside.bin"))
    assert out.startswith("ERROR") and "outside your folders" in out
    assert A.store(ctx).find("file", str(tmp_path / "outside.bin")) is None


def test_analyze_file_inside_roots_is_authorized_on_approval(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path)
    monkeypatch.setattr(security, "_vm", lambda c: FakeVM())
    f = ctx.workspace / "app.bin"
    f.write_bytes(b"MZ")
    security.analyze_file(ctx, str(f))
    assert A.store(ctx).find("file", str(f)) is not None


def test_an_already_authorized_target_is_reused_not_doubled(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path)
    monkeypatch.setattr(security, "_vm", lambda c: FakeVM())
    made = A.store(ctx).grant("network", "10.0.0.5", "owned")
    security.nmap_scan(ctx, "10.0.0.5")
    grants = [g for g in A.store(ctx).grants() if g.kind == "network" and g.target == "10.0.0.5"]
    assert len(grants) == 1 and grants[0].id == made.id


def test_registration_asks_only_for_unauthorized_targets(tmp_path):
    from jarvis.tools import build_registry
    ctx = make_ctx(tmp_path)
    reg = build_registry(ctx.cfg)
    nmap = reg.get("nmap_scan")
    assert nmap.never_auto and nmap.ask_user
    assert nmap.risk_for({"target": "192.168.1.9"}, ctx) == Risk.CONFIRM
    A.store(ctx).grant("network", "192.168.1.9", "owned")
    assert nmap.risk_for({"target": "192.168.1.9"}, ctx) == Risk.SAFE
    # the prompt text states that approving authorizes the target
    said = nmap.describe({"target": "192.168.1.9"})
    assert "authorizes 192.168.1.9" in said and "own" in said
