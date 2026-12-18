"""Defense screen: reading the firewall log, spotting scans and password guessing, looking up addresses,
the report JARVIS gives, alerts, and blocking. Every address here is a documentation or made-up one."""

from __future__ import annotations

import copy
import time
from pathlib import Path

import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import Guard, ToolContext, build_registry
from jarvis.tools import defense as D

SCANNER = "203.0.113.7"  # TEST-NET-3
GUESSER = "198.51.100.23"  # TEST-NET-2


def _fw(rows: list[tuple[float, str, str, str]]) -> str:
    head = ("#Version: 1.5\n#Software: Microsoft Windows Firewall\n#Time Format: Local\n"
            "#Fields: date time action protocol src-ip dst-ip src-port dst-port size tcpflags tcpsyn tcpack tcpwin icmptype icmpcode info path pid\n")
    body = "".join(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))} {a} TCP {ip} 192.168.1.10 51515 {port} 52 S 1 0 64240 - - - RECEIVE 4\n"
                   for t, a, ip, port in rows)
    return head + body


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


@pytest.fixture
def env(tmp_path: Path):
    cfg = copy.deepcopy(DEFAULTS)
    ctx = ToolContext(workspace=tmp_path / "ws", allowed_roots=[tmp_path], data_dir=tmp_path / "data", cfg=cfg)
    now = time.time()
    fw = _fw([(now - 300 + i, "DROP", SCANNER, str(20 + i)) for i in range(15)]
             + [(now - 900, "DROP", "192.168.1.44", "445"), (now - 800, "ALLOW", "192.0.2.9", "443"),
                (now - 3 * 86400, "DROP", "192.0.2.50", "22")])
    raw = {"logins": [{"t": _iso(now - 200 + i * 10), "user": "admin", "type": "3", "ip": GUESSER} for i in range(6)]
                     + [{"t": _iso(now - 100), "user": "me", "type": "2", "ip": "-"}],
           "logins_ok": True, "threats_ok": True,
           "threats": [{"t": _iso(now - 50), "name": "Trojan:Win32/Example", "severity": "5", "action": "True",
                        "what": "file:_C:\\Users\\me\\Downloads\\x.exe", "process": ""}],
           "conns": [{"local": "192.168.1.10", "lport": 50000, "remote": "192.0.2.80", "rport": 4444, "pid": 9, "name": "helper",
                      "path": "C:\\Users\\me\\AppData\\Local\\Temp\\helper.exe"},
                     {"local": "192.168.1.10", "lport": 50001, "remote": "192.0.2.81", "rport": 443, "pid": 10, "name": "chrome",
                      "path": "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"}],
           "listen": [{"local": "0.0.0.0", "lport": 445, "pid": 4, "name": "System", "path": ""},
                      {"local": "127.0.0.1", "lport": 8765, "pid": 11, "name": "python", "path": ""}],
           "blocked_rules": []}
    looked: list[str] = []

    def fetch(ip):
        looked.append(ip)
        return {"city": "Exampleville", "region": "Testshire", "country": "XX", "loc": "48.85,2.35",
                "org": "AS64500 Example Hosting", "hostname": "scan.example.net"}

    w = D.Watch(ctx, runner=lambda h: raw, firewall=lambda cfg: (fw, "test.log"),
                lookup=D.Lookup(tmp_path / "ip.json", True, fetch))
    D._WATCH[id(ctx)] = w
    yield dict(ctx=ctx, cfg=cfg, raw=raw, watch=w, looked=looked, tmp=tmp_path)
    D._WATCH.pop(id(ctx), None)


def test_firewall_log_keeps_only_dropped_incoming(env):
    rows = D.parse_firewall(_fw([(time.time(), "DROP", SCANNER, "22"), (time.time(), "ALLOW", SCANNER, "80")]) + "garbage line\n")
    assert [(r["ip"], r["port"]) for r in rows] == [(SCANNER, "22")]


def test_report_finds_the_scan_the_guessing_the_threat_and_the_odd_program(env):
    d = env["watch"].report(24, fresh=True)
    kinds = {(i["kind"], i["ip"]) for i in d["incidents"]}
    assert ("scan", SCANNER) in kinds and ("guessing", GUESSER) in kinds
    assert ("blocked", "192.168.1.44") in kinds  # a single knock from the home network: low
    assert any(k == "threat" for k, _ in kinds) and ("outgoing", "192.0.2.80") in kinds
    assert ("outgoing", "192.0.2.81") not in kinds  # an ordinary browser connection is not an incident
    assert not any(ip == "192.0.2.50" for _, ip in kinds)  # three days old: outside the window
    assert d["level"] == "high" and d["counts"]["scans"] == 1 and d["counts"]["logins"] == 7
    scan = next(i for i in d["incidents"] if i["kind"] == "scan")
    assert scan["info"]["org"] == "AS64500 Example Hosting" and scan["info"]["lat"] == 48.85
    assert [x["port"] for x in d["exposed"]] == [445]  # 127.0.0.1 only is not an open door
    assert sum(b["blocked"] for b in d["hourly"]) == 16 and len(d["hourly"]) == 24


def test_local_addresses_are_never_sent_for_lookup(env):
    env["watch"].report(24, fresh=True)
    assert "192.168.1.44" not in env["looked"] and all(not D.local_kind(ip) for ip in env["looked"])
    again = len(env["looked"])
    env["watch"].report(24, fresh=True)
    assert len(env["looked"]) == again  # answers are kept


def test_lookups_can_be_turned_off(env, tmp_path):
    lk = D.Lookup(tmp_path / "off.json", False, lambda ip: pytest.fail("must not look up"))
    assert lk.info(SCANNER) == {"where": "the internet", "local": False}


def test_intrusion_report_reads_like_an_answer(env):
    out = D.intrusion_report(env["ctx"], 24)
    assert out.startswith("Act now.") and SCANNER in out and "Example Hosting" in out and "Password guessing" in out
    assert "never acts against them" in out


def test_report_says_what_it_cannot_see(env):
    env["raw"].update({"logins_ok": False, "logins": []})
    env["watch"].firewall = lambda cfg: ("", "no permission to read the log")
    out = D.intrusion_report(env["ctx"], 24)
    assert "Not visible yet" in out and "firewall" in out and "logins" in out


def test_alerts_tell_once_per_incident(env):
    told: list[str] = []
    a = D.Alerts(env["ctx"], told.append)
    first = a.check()
    assert told and any(SCANNER in x for x in first) and not any("192.168.1.44" in x for x in first)  # low: no ping
    assert a.check() == [] and len(told) == 1


def test_block_ip_asks_and_refuses_bad_addresses(env, monkeypatch):
    reg = build_registry(env["cfg"])
    asked: list[str] = []
    guard = Guard(env["ctx"], lambda s: asked.append(s) or False, env["tmp"] / "log.jsonl", auto_approve={"block_ip"})
    assert guard.run(reg.get("block_ip"), {"ip": SCANNER}).startswith("DENIED") and SCANNER in asked[0]
    ran: list[str] = []
    monkeypatch.setattr(D, "_elevated", lambda cmd: ran.append(cmd) or (True, ""))
    assert D.block_ip(env["ctx"], "1.2.3.4; Remove-Item C:\\").startswith("ERROR")
    assert D.block_ip(env["ctx"], "127.0.0.1").startswith("ERROR")
    assert D.block_ip(env["ctx"], SCANNER).startswith("Blocked")
    assert ran == [D._block_command(SCANNER, True)] and f"-RemoteAddress {SCANNER}" in ran[0]


def test_blocked_addresses_are_marked(env):
    env["raw"]["blocked_rules"] = [f"JARVIS block {SCANNER} in", f"JARVIS block {SCANNER} out"]
    d = env["watch"].report(24, fresh=True)
    assert d["blocked_ips"] == [SCANNER] and next(i for i in d["incidents"] if i["ip"] == SCANNER)["blocked"]


def test_the_screen_and_tools_are_registered(env):
    from jarvis.dashboard.apps import APP_FOR
    from jarvis.tools import SCREEN_MODULES

    reg = build_registry(env["cfg"])
    assert "defense" in SCREEN_MODULES and reg.get("intrusion_report") and reg.get("block_ip").never_auto
    assert APP_FOR["intrusion_report"] == "defense"
    assert D.status(env["ctx"])["level"] == "high"
