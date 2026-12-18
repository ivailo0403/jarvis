"""WiFi tools run through the root-owned jarvis-wifi helper, not `sudo timeout airodump-ng`.

The old command put `timeout` outside the VM's sudo rule, so every run failed with
"a terminal is required to read the password". These tests pin the new wiring without a VM:
a fake VM records the command and returns whatever stdout we want.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from jarvis.config import DEFAULTS
from jarvis.memory.local import LocalMemory
from jarvis.security import authz as A
from jarvis.tools import security
from jarvis.tools.registry import ToolContext


@pytest.fixture
def ctx(tmp_path: Path):
    cfg = dict(DEFAULTS)
    cfg["security"] = {"vm": {"host": "127.0.0.1", "port": 2222, "user": "jarvis",
                              "key": str(tmp_path / "key"), "workspace": "/home/jarvis/work"}}
    (tmp_path / "key").write_text("key")
    mem = LocalMemory(tmp_path / "mem.sqlite3")
    c = ToolContext(workspace=tmp_path / "ws", allowed_roots=[tmp_path / "ws"],
                    data_dir=tmp_path / "data", cfg=cfg, memory=mem)
    (tmp_path / "ws").mkdir()
    c.request = "test my own wifi ACME_FiberNet"
    return c


class FakeVM:
    def __init__(self, out="CH 6 ESSID ACME_FiberNet", rc=0, iface="wlan0"):
        self.out, self.rc, self.iface, self.ran = out, rc, iface, []

    def run(self, argv, timeout=300):
        cmd = argv if isinstance(argv, str) else argv
        if isinstance(cmd, list) and cmd[:2] == ["bash", "-lc"]:  # the _wifi_iface probe
            return (0, self.iface) if self.iface else (0, "")
        self.ran.append(cmd)
        return self.rc, self.out


def _grant(ctx):
    A.store(ctx).grant("wifi", "ACME_FiberNet", "owned", own_network=True)


def test_wifi_scan_calls_the_helper_not_raw_timeout(ctx, monkeypatch):
    vm = FakeVM()
    monkeypatch.setattr(security, "_vm", lambda c: vm)
    _grant(ctx)
    out = security.wifi_scan(ctx, "ACME_FiberNet")
    assert vm.ran == [["sudo", "-n", "/usr/local/sbin/jarvis-wifi", "scan", "wlan0", "ACME_FiberNet", "20"]]
    assert "timeout" not in " ".join(vm.ran[0]) and "ACME_FiberNet" in out


def test_wifi_capture_calls_the_helper_with_a_safe_name(ctx, monkeypatch):
    vm = FakeVM(out="1 handshake captured")
    monkeypatch.setattr(security, "_vm", lambda c: vm)
    _grant(ctx)
    security.wifi_capture(ctx, "ACME_FiberNet", seconds=9000)  # clamped to 600
    assert vm.ran[0] == ["sudo", "-n", "/usr/local/sbin/jarvis-wifi", "capture",
                         "wlan0", "ACME_FiberNet", "600", "ACME_FiberNet"]


def test_wifi_needs_the_adapter_when_there_is_no_interface(ctx, monkeypatch):
    monkeypatch.setattr(security, "_vm", lambda c: FakeVM(iface=""))
    _grant(ctx)
    assert "USB WiFi adapter" in security.wifi_scan(ctx, "ACME_FiberNet")


def test_old_vm_without_the_helper_gets_a_how_to_fix(ctx, monkeypatch):
    err = ("[stderr]\nsudo: a terminal is required to read the password; either use ssh's -t option "
           "or configure an askpass helper\nsudo: a password is required")
    monkeypatch.setattr(security, "_vm", lambda c: FakeVM(out=err, rc=1))
    _grant(ctx)
    out = security.wifi_scan(ctx, "ACME_FiberNet")
    assert "install_wifi_helper.sh" in out and "doesn't have" in out


def test_wifi_authorizes_its_own_network_on_approval(ctx, monkeypatch):
    # No separate grant: reaching the tool means the user approved the Allow prompt, which authorizes
    # the network (own_network) and runs. (A new network's prompt is CONFIRM + never_auto + ask_user.)
    monkeypatch.setattr(security, "_vm", lambda c: FakeVM())
    assert A.store(ctx).find("wifi", "ACME_FiberNet") is None
    out = security.wifi_scan(ctx, "ACME_FiberNet")
    assert "ACME_FiberNet" in out
    g = A.store(ctx).find("wifi", "ACME_FiberNet")
    assert g is not None and g.own_network and g.basis == "owned"
