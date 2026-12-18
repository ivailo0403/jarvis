"""Maltrail and Suricata on the Defense screen. Every address here is a documentation or made-up one."""

from __future__ import annotations

import copy
import json
import subprocess
import time
from pathlib import Path

import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import ToolContext
from jarvis.tools import defense as D
from jarvis.tools import netsensors as N

C2 = "203.0.113.66"  # TEST-NET-3
SCANNER = "198.51.100.9"  # TEST-NET-2


def _stamp(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) + ".123456"


def maltrail_lines(now: float) -> list[str]:
    return [
        f'"{_stamp(now - 60)}" pc 192.168.1.10 50000 {C2} 443 TCP IP {C2} "malware (test)" (static)',
        f'"{_stamp(now - 30)}" pc 192.168.1.10 50001 {C2} 443 TCP IP {C2} "malware (test)" (static)',
        f'"{_stamp(now - 20)}" pc 192.168.1.10 53000 192.168.1.1 53 UDP DNS login-bank.example "phishing ""kit""" abuse.example',
        f'"{_stamp(now - 10)}" pc {SCANNER} 41000 192.168.1.10 22 TCP IP {SCANNER} "known attacker" (static)',
        json.dumps({"timestamp": int(now - 5), "time": _stamp(now - 5), "sensor": "pc", "severity": "low", "src_ip": "192.168.1.10",
                    "src_port": 50100, "dst_ip": "192.0.2.77", "dst_port": 80, "proto": "TCP", "type": "UA",
                    "trail": "sqlmap", "info": "(suspicious) (heuristic)", "reference": "(heuristic)"}),
        "garbage", "",
    ]


def eve_lines(now: float) -> list[str]:
    def ts(t):
        return time.strftime("%Y-%m-%dT%H:%M:%S.000000+0000", time.gmtime(t))
    return [
        json.dumps({"timestamp": ts(now - 40), "event_type": "alert", "src_ip": SCANNER, "src_port": 41000, "dest_ip": "192.168.1.20",
                    "dest_port": 445, "proto": "TCP", "host": "sensor", "alert": {"signature": "ET SCAN Suspicious inbound to SMB",
                                                                                  "signature_id": 2001, "severity": 2, "category": "Attempted Information Leak"}}),
        json.dumps({"timestamp": ts(now - 30), "event_type": "alert", "src_ip": "192.168.1.20", "src_port": 50000, "dest_ip": C2,
                    "dest_port": 443, "proto": "TCP", "alert": {"signature": "ET MALWARE Example CnC Beacon", "signature_id": 2002, "severity": 1}}),
        json.dumps({"timestamp": ts(now - 20), "event_type": "flow", "src_ip": "192.168.1.20"}),
        "not json",
    ]


@pytest.fixture
def env(tmp_path: Path):
    cfg = copy.deepcopy(DEFAULTS)
    logs = tmp_path / "maltrail"
    logs.mkdir()
    now = time.time()
    (logs / f"{time.strftime('%Y-%m-%d', time.localtime(now))}.log").write_text("\n".join(maltrail_lines(now)), encoding="utf-8")
    eve = tmp_path / "alerts.json"
    eve.write_text("\n".join(eve_lines(now)), encoding="utf-8")
    cfg["defense"].update(maltrail_logs=str(logs), suricata_eve=str(eve))
    ctx = ToolContext(workspace=tmp_path / "ws", allowed_roots=[tmp_path], data_dir=tmp_path / "data", cfg=cfg)
    return dict(cfg=cfg, ctx=ctx, now=now, tmp=tmp_path)


def test_maltrail_lines_text_and_json():
    hits = N.parse_maltrail(maltrail_lines(time.time()))
    assert [h["type"] for h in hits] == ["IP", "IP", "DNS", "IP", "UA"]
    assert [h["level"] for h in hits] == ["high", "high", "medium", "low", "low"]
    assert hits[2]["trail"] == "login-bank.example" and "phishing" in hits[2]["info"] and hits[2]["ref"] == "abuse.example"


def test_maltrail_severity_matches_its_own_rule():
    assert N.severity("ransomware (example)", "") == "high"
    assert N.severity("malware distribution", "") == "medium"
    assert N.severity("mass scanner", "") == "low"
    assert N.severity("something new", "") == "medium"


def test_suricata_alerts_only():
    hits = N.parse_eve(eve_lines(time.time()))
    assert [(h["signature"], h["level"]) for h in hits] == [("ET SCAN Suspicious inbound to SMB", "medium"), ("ET MALWARE Example CnC Beacon", "high")]


def test_hits_become_incidents_with_the_program_talking_to_it(env):
    mt, src = N.read_maltrail(env["cfg"], env["now"] - 3600, env["now"])
    su, ssrc = N.read_suricata(env["cfg"], env["now"] - 3600)
    assert src["ok"] and ssrc["ok"] and len(mt) == 5 and len(su) == 2
    conns = [{"remote": C2, "rport": 443, "pid": 4321, "name": "updater", "path": "C:\\Users\\me\\AppData\\Local\\Temp\\updater.exe"}]
    items = N.incidents(mt, su, conns, D.local_kind)
    c2 = next(i for i in items if i["kind"] == "trail" and i["ip"] == C2)
    assert c2["level"] == "high" and c2["count"] == 2 and c2["pids"] == [4321] and "updater" in c2["detail"]
    dns = next(i for i in items if i["kind"] == "trail" and i["trail"] == "login-bank.example")
    assert dns["ip"] == "" and "DNS" in dns["detail"]  # never the router
    assert next(i for i in items if i["ip"] == SCANNER and i["kind"] == "trail")["level"] == "low"
    ids = {i["rule"]: i for i in items if i["kind"] == "ids"}
    assert ids["ET MALWARE Example CnC Beacon"]["ip"] == C2 and ids["ET SCAN Suspicious inbound to SMB"]["ip"] == SCANNER
    assert len({D.incident_key(i) for i in items}) == len(items)


def test_jarvis_own_address_lookups_are_not_alarms():
    lines = [f'"{_stamp(time.time())}" pc 192.168.1.10 50000 192.168.1.1 53 UDP DNS ipinfo.io "reputation (suspicious)" (static)']
    assert N.parse_maltrail(lines) and N.incidents(N.parse_maltrail(lines), [], [], D.local_kind) == []


def test_trail_incidents_pair_each_process_id_with_its_program():
    mt = N.parse_maltrail(maltrail_lines(time.time()))
    conns = [{"remote": C2, "rport": 443, "pid": 4321, "name": "updater", "path": "C:\\Temp\\updater.exe"}]
    c2 = next(i for i in N.incidents(mt, [], conns, D.local_kind) if i["ip"] == C2)
    assert c2["pidpaths"] == [(4321, "C:\\Temp\\updater.exe")]


def test_report_and_screen_show_them(env):
    w = D.Watch(env["ctx"], runner=lambda h: {}, firewall=lambda cfg: ("", "t"), lookup=D.Lookup(env["tmp"] / "ip.json", False, lambda ip: {}))
    d = w.report(24, fresh=True)
    assert d["sources"]["maltrail"]["ok"] and d["sources"]["suricata"]["ok"]
    assert d["counts"]["network"] == 6 and d["level"] == "high"
    assert "Known-bad address" in D.intrusion_report.__globals__["WHAT"]["trail"]


def test_missing_sensors_say_what_to_do(tmp_path):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["defense"]["maltrail_logs"] = str(tmp_path / "nope")
    assert "setup_maltrail.ps1" in N.read_maltrail(cfg, 0)[1]["note"]
    assert "sensor box" in N.read_suricata(cfg, 0)[1]["note"]


def test_suricata_over_ssh_uses_the_fixed_command_and_caches(monkeypatch):
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "\n".join(eve_lines(time.time())), "")

    N._SSH_CACHE.clear()
    cfg = copy.deepcopy(DEFAULTS)
    cfg["defense"]["suricata_ssh"] = "jarvis-reader@sensor.example:2200"
    hits, src = N.read_suricata(cfg, time.time() - 3600, runner)
    assert src["ok"] and len(hits) == 2
    assert calls[0][-2:] == ["jarvis-reader@sensor.example", "alerts"] and "2200" in calls[0] and "BatchMode=yes" in calls[0]
    N.read_suricata(cfg, time.time() - 3600, runner)
    assert len(calls) == 1  # cached for a minute
    cfg["defense"]["suricata_ssh"] = "bad target; rm -rf /"
    N._SSH_CACHE.clear()
    assert not N.read_suricata(cfg, 0, runner)[1]["ok"] and len(calls) == 1


def test_a_malware_hit_starts_guard_mode(env, monkeypatch):
    from jarvis.tools import guardmode as G

    assert "trail" in G.TRIGGERS and "ids" in G.TRIGGERS
    ips, frozen = G.targets([{"kind": "trail", "level": "high", "ip": C2, "pids": [4321], "procs": ["C:\\Temp\\updater.exe"], "detail": "x"}])
    assert ips == [C2] and frozen[0]["pid"] == 4321


def test_sensor_script_gives_the_pc_a_read_only_key():
    s = (Path(__file__).resolve().parents[1] / "scripts" / "defense" / "sensor" / "setup_sensor.sh").read_text(encoding="utf-8")
    assert 'restrict,command="tail -c 4000000 /var/log/suricata/alerts.json"' in s and "passwd -l jarvis-reader" in s
    ps = (Path(__file__).resolve().parents[1] / "scripts" / "defense" / "setup_maltrail.ps1").read_text(encoding="utf-8")
    assert "CAPTURE_BUFFER_SIZE' '64MB'" in ps and "sha256" in ps and "DISABLE_TRAIL_UPDATES" in ps
