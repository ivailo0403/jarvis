"""The Defense screen's Info button: everything behind one warning. Every address, name and path is made up."""

from __future__ import annotations

import copy
import json
import time
from pathlib import Path

import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import ToolContext
from jarvis.tools import defense as D
from jarvis.tools import defense_info as I

SCANNER = "203.0.113.7"  # TEST-NET-3
GUESSER = "198.51.100.23"  # TEST-NET-2


def _fw(rows):
    head = ("#Version: 1.5\n#Fields: date time action protocol src-ip dst-ip src-port dst-port size tcpflags tcpsyn tcpack tcpwin "
            "icmptype icmpcode info path pid\n")
    return head + "".join(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))} DROP TCP {ip} 192.168.1.10 51515 {port} 52 S 1 0 64240 - - - RECEIVE 4\n"
                          for t, ip, port in rows)


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


@pytest.fixture
def env(tmp_path: Path):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["defense"]["guard"] = "off"
    ctx = ToolContext(workspace=tmp_path / "ws", allowed_roots=[tmp_path], data_dir=tmp_path / "data", cfg=cfg)
    now = time.time()
    drop = tmp_path / "Temp" / "stealer.exe"
    drop.parent.mkdir()
    drop.write_bytes(b"MZ not really a program")
    raw = {"logins": [{"t": _iso(now - 200 + i * 10), "user": f"admin{i % 2}", "type": "3", "ip": GUESSER, "host": "KALI", "port": "0"}
                      for i in range(6)],
           "logins_ok": True, "threats_ok": True, "threats": [], "listen": [], "blocked_rules": [f"JARVIS block {GUESSER} in"],
           "conns": [], "bait": [{"t": _iso(now - 30), "file": "C:\\Users\\me\\Documents\\Passwords.kdbx", "user": "me", "pid": 4242,
                                  "process": str(drop)}]}
    fw = _fw([(now - 300 + i, SCANNER, str(20 + i)) for i in range(15)])
    w = D.Watch(ctx, runner=lambda h: raw, firewall=lambda c: (fw, "test.log"),
                lookup=D.Lookup(tmp_path / "ip.json", True, lambda ip: {"city": "Exampleville", "country": "XX", "loc": "1,2",
                                                                       "org": "AS64500 Example Hosting", "hostname": "scan.example.net"}))
    D._save(w.hunt.path, {"last": now, "ran": now, "note": "", "baseline": [], "baseline_at": 1, "items": [
        {"t": now - 20, "rule": "Suspicious Encoded PowerShell", "level": "high", "channel": "Microsoft-Windows-Sysmon/Operational",
         "event": 1, "record": 77, "details": "Cmdline: powershell -enc AAAA", "tactics": ["Exec"], "rule_id": "abc-123",
         "proc": "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe <- " + str(drop), "pid": 5150,
         "fields": {"Cmdline": "powershell -enc AAAA", "User": "PC\\me", "ParentImage": str(drop),
                    "TargetFilename": "C:\\Users\\me\\AppData\\Roaming\\evil.ps1", "DestinationIp": SCANNER},
         "extra": {"TargetObject": "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\Updater"},
         "techniques": ["attack.t1059.001"], "computer": "PC", "rule_file": "proc_creation_win_powershell_enc.yml", "author": "someone"}]})
    D._WATCH[id(ctx)] = w
    yield dict(ctx=ctx, watch=w, drop=drop, now=now)
    D._WATCH.pop(id(ctx), None)


def _key(env, kind):
    d = env["watch"].report(24, fresh=True)
    return next(i["key"] for i in d["incidents"] if i["kind"] == kind)


def _details(env, kind, **kw):
    kw.setdefault("rdns", lambda ip: "rdns.example.net")
    kw.setdefault("signer", lambda paths: {})
    kw.setdefault("running", lambda paths: {})
    return I.details(env["ctx"], _key(env, kind), **kw)


def test_a_port_scan_shows_the_address_every_packet_and_where_to_look_it_up(env):
    d = _details(env, "scan")
    assert d["title"] == "Port scan" and d["what_it_means"] and d["what_to_do"]
    assert d["records_total"] == 15 and {r["port"] for r in d["records"]} == {str(p) for p in range(20, 35)}
    a = d["address"]
    assert a["ip"] == SCANNER and a["reverse_dns"] == "rdns.example.net" and a["org"] == "AS64500 Example Hosting"
    assert a["firewall_drops"] == 15 and len(a["ports_tried"]) == 15 and a["version"] == 4
    assert any("abuseipdb.com/check/" + SCANNER in l["url"] for l in a["links"])
    assert d["timeline"] and all(x["source"] == "firewall" for x in d["timeline"])
    json.dumps(d)  # the screen gets it as JSON


def test_password_guessing_lists_each_account_tried_and_how(env):
    d = _details(env, "guessing")
    assert d["records_total"] == 6 and {r["account"] for r in d["records"]} == {"admin0", "admin1"}
    assert d["records"][0]["how"].startswith("over the network") and d["records"][0]["computer"] == "KALI"
    assert set(d["accounts"]) == {"admin0", "admin1"} and d["address"]["blocked_by_you"] is True


def test_a_bait_read_names_the_file_the_account_and_the_program_with_its_hash(env):
    d = _details(env, "bait", running=lambda paths: {str(env["drop"]): [{"pid": 4242, "cmdline": "stealer.exe -x", "user": "me", "started": 1.0,
                                                                         "status": "stopped", "parents": [], "connections": []}]})
    assert d["records"][0]["file"].endswith("Passwords.kdbx") and d["records"][0]["account"] == "me"
    p = next(p for p in d["programs"] if p["path"] == str(env["drop"]))
    import hashlib

    assert p["exists"] and p["sha256"] == hashlib.sha256(env["drop"].read_bytes()).hexdigest() and p["size"] > 0
    assert p["odd_place"] and p["running"][0]["pid"] == 4242 and "virustotal.com/gui/file/" in p["links"][0]["url"]
    assert d["files"] == ["C:\\Users\\me\\Documents\\Passwords.kdbx"] and d["guard"]["would_act"] is False  # guard is off in this test


def test_a_sigma_hit_shows_every_event_field_the_rule_and_what_it_touched(env):
    d = _details(env, "sigma")
    r = d["records"][0]
    assert r["fields"]["Cmdline"] == "powershell -enc AAAA" and r["more_fields"]["TargetObject"].endswith("Run\\Updater")
    assert d["rule"]["id"] == "abc-123" and d["rule"]["file"].endswith(".yml") and d["rule"]["author"] == "someone"
    assert any(l["url"] == "https://attack.mitre.org/techniques/T1059/001/" for l in d["links"])
    assert "C:\\Users\\me\\AppData\\Roaming\\evil.ps1" in d["files"] and d["registry"][0].endswith("Run\\Updater")
    assert "PC\\me" in d["accounts"] and SCANNER in d["other_addresses"]
    assert str(env["drop"]) in [p["path"] for p in d["programs"]]


def test_an_unknown_key_says_to_refresh(env):
    env["watch"].report(24, fresh=True)
    assert "Refresh" in I.details(env["ctx"], "nope|x|y")["error"]


def test_hunt_keeps_event_fields_for_the_newest_hits_only():
    line = json.dumps({"Timestamp": "2026-12-18 10:00:00.000 +00:00", "RuleTitle": "R", "Level": "high", "Channel": "Security",
                       "EventID": 1, "RecordID": 1, "Details": {"Cmdline": "x" * 5000, "User": "u"}, "ExtraFieldInfo": {"Hashes": "SHA256=AB"},
                       "MitreTags": ["attack.t1059"], "Computer": "PC"})
    d = D.parse_hayabusa([line])[0]
    assert len(d["fields"]["Cmdline"]) == 600 and d["fields"]["User"] == "u" and d["extra"]["Hashes"] == "SHA256=AB"
    assert d["techniques"] == ["attack.t1059"] and d["computer"] == "PC"


def test_the_dashboard_serves_it_behind_its_token(tmp_path, monkeypatch):
    from jarvis.dashboard.core import Core
    from jarvis.dashboard.server import Dashboard
    from tests.test_dashboard import parts, serve

    agent, power, brain, ws = parts(tmp_path)
    seen = []
    monkeypatch.setattr(I, "details", lambda ctx, key: seen.append(key) or {"key": key, "title": "Port scan"})
    core = Core(agent, DEFAULTS, confirm_timeout=5)
    d = serve(Dashboard(core, power, voice=None, port=0), brain, ws)
    try:
        assert d.client.get("/api/defense/info", params={"key": "scan|203.0.113.7|"}).json()["title"] == "Port scan"
        assert seen == ["scan|203.0.113.7|"]
        import httpx

        assert httpx.get(d.url + "/api/defense/info?key=x", timeout=5).status_code in (401, 403)
    finally:
        d.client.close()
        d.stop()
        core.close()
