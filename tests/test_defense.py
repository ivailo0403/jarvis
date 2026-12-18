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
    cfg["defense"]["guard"] = "off"  # these tests are about alerts; Guard mode must never act on the real PC from a test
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


# ---------------- deep defense: Sigma hunting, tampering, bait files, copies off the PC ----------------
HB_LINES = [
    '{"Timestamp":"2026-12-18 10:00:00.000 +00:00","RuleTitle":"Suspicious Encoded PowerShell","Level":"high","Channel":"Microsoft-Windows-PowerShell/Operational","EventID":4104,"RecordID":11,"Details":{"ScriptBlock":"-enc SQBFAFgA"},"MitreTactics":["Exec"],"RuleID":"x1"}',
    '{"Timestamp":"2026-12-18 10:05:00.000 +00:00","RuleTitle":"Suspicious Encoded PowerShell","Level":"med","Channel":"Microsoft-Windows-PowerShell/Operational","EventID":4104,"RecordID":12,"Details":"ScriptBlock: -enc AAAA","MitreTactics":"Exec ¦ Evas"}',
    '{"Timestamp":"2026-12-18 10:06:00.000 +00:00","RuleTitle":"Logon","Level":"info","Channel":"Security","EventID":4624,"RecordID":13}',
    'not json', '',
]


def test_hayabusa_output_becomes_detections():
    got = D.parse_hayabusa(HB_LINES)
    assert [(d["rule"], d["level"]) for d in got] == [("Suspicious Encoded PowerShell", "high"), ("Suspicious Encoded PowerShell", "medium")]
    assert got[0]["tactics"] == ["Exec"] and got[1]["tactics"] == ["Exec", "Evas"] and "SQBFAFgA" in got[0]["details"]
    inc = D.sigma_incidents(got)
    assert len(inc) == 1 and inc[0]["count"] == 2 and inc[0]["level"] == "high" and inc[0]["tactics"] == ["Evas", "Exec"]


def test_hunt_exports_recent_logs_runs_hayabusa_and_keeps_new_detections_once(env, monkeypatch, tmp_path):
    exe = tmp_path / "hb" / "hayabusa-3.0.0-win-x64.exe"
    exe.parent.mkdir()
    exe.write_text("")
    env["cfg"]["defense"]["hayabusa"] = str(exe)
    calls = []

    class R:
        def __init__(self, rc=0):
            self.returncode, self.stdout, self.stderr = rc, "", ""

    def runner(argv, cwd=None):
        calls.append((argv, cwd))
        if argv[0] == str(exe):
            Path(argv[argv.index("--output") + 1]).write_text("\n".join(HB_LINES[:2]), encoding="utf-8")
        return R()

    hunt = D.Hunt(env["ctx"], runner)
    now = D._iso("2026-12-18T11:00:00Z")
    st = hunt.run(now)
    assert st["new"] == 2 and st["note"] == "" and len(st["items"]) == 2
    exports = [a for a, _ in calls if a[0] == "wevtutil"]
    assert len(exports) == len(D.HUNT_CHANNELS) and all("timediff(@SystemTime) <= 86400000" in a[4] for a in exports)  # first run: a day
    hb = next((a, c) for a, c in calls if a[0] == str(exe))
    assert hb[0][1] == "dfir-timeline" and hb[0][-2:] == ["-t", "jsonl"] and hb[1] == str(exe.parent)
    calls.clear()
    st = hunt.run(now + 600)
    assert st["new"] == 0 and len(st["items"]) == 2  # the same records aren't counted twice
    assert "timediff(@SystemTime) <= 660000" in [a for a, _ in calls if a[0] == "wevtutil"][0][4]  # since last run, plus a minute


def test_hunt_says_when_hayabusa_is_missing(env):
    env["cfg"]["defense"]["hayabusa"] = str(env["tmp"] / "nope.exe")
    st = D.Hunt(env["ctx"], lambda argv, cwd=None: pytest.fail("must not run")).run()
    assert "setup_deep_defense" in st["note"]


def test_signs_of_tampering_and_bait_reads_are_high(env):
    import os

    now = time.time()
    raw = {"wiped": [{"t": _iso(now - 60), "log": "Security"}], "sysmon": "Stopped", "defender": {"realtime": False, "antivirus": True},
           "bait": [{"t": _iso(now - 30), "file": "C:\\Users\\me\\Desktop\\bank-logins.txt", "user": "me", "pid": 4242, "process": "C:\\Windows\\System32\\cmd.exe"},
                    {"t": _iso(now - 20), "file": "C:\\Users\\me\\Desktop\\bank-logins.txt", "user": "SYSTEM", "pid": 7, "process": "C:\\ProgramData\\Microsoft\\Windows Defender\\MsMpEng.exe"},
                    {"t": _iso(now - 10), "file": "C:\\Users\\me\\Documents\\Passwords.kdbx", "user": "me", "pid": os.getpid(), "process": "C:\\x\\python.exe"}]}
    got = D.tamper_incidents(raw, now - 3600)
    kinds = sorted(i["kind"] for i in got)
    assert kinds == ["bait", "tamper", "tamper", "wiped"] and all(i["level"] == "high" for i in got)
    bait = next(i for i in got if i["kind"] == "bait")
    assert "cmd.exe" in bait["detail"] and "MsMpEng" not in bait["detail"] and bait["count"] == 1  # antivirus and JARVIS itself don't count
    assert D.tamper_incidents({"sysmon": "Running", "defender": {"realtime": True, "antivirus": True}}, now - 3600) == []


def test_only_recent_events_name_a_process_to_freeze(env):
    # Windows reuses process ids: an id from an older event may belong to another program by now.
    now = time.time()
    raw = {"bait": [{"t": _iso(now - 3000), "file": "C:\\Users\\me\\Desktop\\bank-logins.txt", "user": "me", "pid": 111, "process": "C:\\Temp\\old.exe"},
                    {"t": _iso(now - 30), "file": "C:\\Users\\me\\Desktop\\bank-logins.txt", "user": "me", "pid": 222, "process": "C:\\Temp\\new.exe"}]}
    bait = next(i for i in D.tamper_incidents(raw, now - 3600) if i["kind"] == "bait")
    assert bait["pids"] == [222] and bait["pidpaths"] == [(222, "C:\\Temp\\new.exe")] and bait["count"] == 2
    hit = lambda t, pid: {"t": t, "rule": "Suspicious Child", "level": "high", "tactics": [], "details": "x", "pid": pid,
                          "proc": "C:\\Windows\\System32\\schtasks.exe <- C:\\Windows\\System32\\cmd.exe"}
    inc = D.sigma_incidents([hit(now - 3000, 333)])[0]
    assert inc["pids"] == [] and inc["pidpaths"] == []
    inc = D.sigma_incidents([hit(now - 3000, 333), hit(now - 5, 444)])[0]
    assert inc["pids"] == [444] and inc["pidpaths"] == [(444, "C:\\Windows\\System32\\schtasks.exe")]


def test_tampering_reaches_the_report_and_the_screen(env):
    env["raw"].update({"sysmon": "Running", "wiped": [{"t": _iso(time.time() - 60), "log": "Security"}]})
    d = env["watch"].report(24, fresh=True)
    assert d["counts"]["tamper"] == 1 and any(i["kind"] == "wiped" for i in d["incidents"])
    assert d["sources"]["sysmon"]["ok"] and "Logs erased" in D.intrusion_report(env["ctx"], 24)


def test_alerts_are_copied_off_the_pc(env, tmp_path):
    off = tmp_path / "cloud"
    env["cfg"]["defense"]["offsite_folder"] = str(off)
    told = []
    D.Alerts(env["ctx"], told.append).check()
    files = list(off.glob("alerts-*.jsonl"))
    assert files and SCANNER in files[0].read_text(encoding="utf-8") and "Copied off this PC" in told[0]
    env["cfg"]["defense"]["offsite_folder"] = ""
    assert D.offsite_dir(env["cfg"]) is None


def test_firewall_permission_problem_names_our_log_not_windows_folder(monkeypatch, tmp_path):
    ours, readable, windows = tmp_path / "ours.log", tmp_path / "readable.log", tmp_path / "win.log"
    for p in (ours, windows):
        p.write_text("#Fields: x\n")
    monkeypatch.setattr(D, "FIREWALL_LOGS", (str(ours), str(readable), str(windows)))
    real_open = Path.open

    def locked(self, *a, **k):
        if self in (ours, windows):
            raise PermissionError(13, "denied")
        return real_open(self, *a, **k)

    monkeypatch.setattr(Path, "open", locked)
    text, why = D.read_firewall({})
    assert text == "" and str(ours) in why and str(windows) not in why and "task" in why
    readable.write_text("#Fields: date time action\n")  # the SYSTEM task's copy, used when granting was refused
    text, path = D.read_firewall({})
    assert path == str(readable) and text.startswith("#Fields")


def test_hunt_falls_back_to_the_old_hayabusa_command(env, tmp_path):
    exe = tmp_path / "hb" / "hayabusa-3.0.0-win-x64.exe"
    exe.parent.mkdir()
    exe.write_text("")
    env["cfg"]["defense"]["hayabusa"] = str(exe)
    used = []

    class R:
        def __init__(self, rc, err=""):
            self.returncode, self.stdout, self.stderr = rc, "", err

    def runner(argv, cwd=None):
        if argv[0] != str(exe):
            return R(0)
        used.append(argv[1])
        if argv[1] == "dfir-timeline":
            return R(2, "error: unrecognized subcommand 'dfir-timeline'")
        Path(argv[argv.index("--output") + 1]).write_text("\n".join(HB_LINES[:2]), encoding="utf-8")
        return R(0)

    hunt = D.Hunt(env["ctx"], runner)
    st = hunt.run(D._iso("2026-12-18T11:00:00Z"))
    assert used == ["dfir-timeline", "json-timeline"] and st["new"] == 2 and st["hb_style"] == "json"
    used.clear()
    hunt.run(D._iso("2026-12-18T11:10:00Z"))
    assert used == ["json-timeline"]  # it remembers which one works


def test_generic_sysmon_alert_rules_are_dropped():
    noisy = '{"Timestamp":"2026-12-18 10:07:00.000 +00:00","RuleTitle":"Proc Access (Sysmon Alert)","Level":"high","Channel":"Microsoft-Windows-Sysmon/Operational","EventID":10,"RecordID":14}'
    got = D.parse_hayabusa(HB_LINES + [noisy], D.HUNT_IGNORE_DEFAULT)
    assert {d["rule"] for d in got} == {"Suspicious Encoded PowerShell"}
    assert len(D.parse_hayabusa([noisy])) == 1  # only when asked


def test_first_hunt_is_the_baseline_and_only_new_rules_alert(env, tmp_path):
    exe = tmp_path / "hb" / "hayabusa-4.5.2-win-x64.exe"
    exe.parent.mkdir()
    exe.write_text("")
    env["cfg"]["defense"]["hayabusa"] = str(exe)
    batches = [HB_LINES[:1], HB_LINES[:1] + [
        '{"Timestamp":"2026-12-18 10:30:00.000 +00:00","RuleTitle":"LSASS Memory Dump","Level":"high","Channel":"Microsoft-Windows-Sysmon/Operational","EventID":10,"RecordID":99}']]
    argvs = []

    class R:
        returncode, stdout, stderr = 0, "", ""

    def runner(argv, cwd=None):
        if argv[0] == str(exe):
            argvs.append(argv)
            Path(argv[argv.index("--output") + 1]).write_text("\n".join(batches[len(argvs) - 1]), encoding="utf-8")
        return R()

    hunt = D.Hunt(env["ctx"], runner)
    st = hunt.run(D._iso("2026-12-18T10:20:00Z"))
    assert st["baseline"] == ["Suspicious Encoded PowerShell"]
    assert argvs[0][argvs[0].index("--min-level") + 1] == "medium"
    st = hunt.run(D._iso("2026-12-18T10:40:00Z"))
    assert st["baseline"] == ["Suspicious Encoded PowerShell"]  # set once
    inc = {i["rule"]: i for i in D.sigma_incidents(hunt.detections(0), st["baseline"])}
    assert inc["Suspicious Encoded PowerShell"]["level"] == "low" and inc["Suspicious Encoded PowerShell"]["known"]
    assert inc["LSASS Memory Dump"]["level"] == "high" and not inc["LSASS Memory Dump"]["known"]


def test_marking_a_rule_normal_only_covers_that_program(env):
    def hit(rec, proc):
        return {"t": 1000.0 + rec, "rule": "Potential Shellcode Injection", "level": "medium", "channel": "Sysmon", "event": 8,
                "record": rec, "details": "", "tactics": [], "rule_id": "", "proc": proc}
    vendor, other = r"C:\Program Files\Vendor\svc.exe", r"C:\Users\x\AppData\Local\Temp\evil.exe"
    assert D._program({"Proc": vendor}) == vendor
    assert D._program({"Cmdline": f'"{vendor}" /run'}) == vendor
    out = D.defense_mark(env["ctx"], "normal", rule="Potential Shellcode Injection", program=vendor)
    assert "won't alert" in out
    inc = D.sigma_incidents([hit(1, vendor), hit(2, other)], (), D.Marks(env["ctx"]).normal())
    by = {i["proc"]: i for i in inc}
    assert by[vendor]["level"] == "low" and by[vendor]["marked"] and by[other]["level"] == "medium" and not by[other]["known"]
    D.defense_mark(env["ctx"], "not_normal", rule="Potential Shellcode Injection", program=vendor)
    assert not D.Marks(env["ctx"]).normal()


def test_dismissed_incident_comes_back_when_it_happens_again(env):
    i = {"kind": "bait", "ip": "", "level": "high", "detail": "bait file x was opened by y", "last": time.time() - 5}
    D.defense_mark(env["ctx"], "dismiss", key=D.incident_key(i))
    D.Marks(env["ctx"]).apply([i])
    assert i["level"] == "low" and i["dismissed"]
    again = {"kind": "bait", "ip": "", "level": "high", "detail": "bait file x was opened by y", "last": time.time() + 5}
    D.Marks(env["ctx"]).apply([again])
    assert again["level"] == "high" and not again.get("dismissed")


def test_defense_mark_always_asks():
    from jarvis.tools.registry import Registry, Risk
    reg = Registry()
    D.register(reg)
    t = reg.get("defense_mark")
    assert t.risk == Risk.CONFIRM and t.never_auto


def test_shells_are_marked_only_with_the_program_that_started_them(env):
    cmd, claude = r"C:\WINDOWS\system32\cmd.exe", r"C:\Program Files\WindowsApps\Vendor.App\app\claude.exe"
    assert D._program({"Cmdline": f'{cmd} /d /s /c "x"', "Proc": cmd, "ParentCmdline": f'"{claude}" --type=x'}) == f"{cmd} <- {claude}"
    assert D._program({"Proc": cmd}, {"ParentImage": claude}) == f"{cmd} <- {claude}"
    assert D._program({"Proc": cmd}) == ""  # no parent known: can't be marked
    assert D._program({"Proc": cmd}, {"ParentProcessName": claude}) == f"{cmd} <- {claude}"  # Security 4688 hits
    assert "ERROR" in D.defense_mark(env["ctx"], "normal", rule="Susp CmdLine", program=cmd)
    assert "won't alert" in D.defense_mark(env["ctx"], "normal", rule="Susp CmdLine", program=f"{cmd} <- {claude}")
    old = {"t": 1.0, "rule": "Other", "level": "medium", "channel": "", "event": 1, "record": 1, "details": "", "tactics": [],
           "rule_id": "", "proc": cmd}  # stored by an older version
    assert D.sigma_incidents([old])[0]["proc"] == ""  # no Mark normal button for it


def test_old_marks_on_a_bare_shell_are_ignored(env):
    D._save(D.Marks(env["ctx"]).path, {"normal": [{"rule": "Susp CmdLine", "proc": r"C:\WINDOWS\system32\cmd.exe"},
                                                  {"rule": "Shellcode", "proc": r"C:\Program Files\Vendor\svc.exe"}]})
    assert D.Marks(env["ctx"]).normal() == {("Shellcode", r"c:\program files\vendor\svc.exe")}


def test_a_new_parser_rereads_the_last_day(env, tmp_path):
    exe = tmp_path / "hb" / "hayabusa-4.5.2-win-x64.exe"
    exe.parent.mkdir()
    exe.write_text("")
    env["cfg"]["defense"]["hayabusa"] = str(exe)
    now = D._iso("2026-12-18T11:00:00Z")
    old = {"t": now - 600, "rule": "Suspicious Encoded PowerShell", "level": "high", "channel": "Microsoft-Windows-PowerShell/Operational",
           "event": 4104, "record": 11, "details": "", "tactics": [], "rule_id": "", "proc": r"C:\Windows\System32\cmd.exe"}
    D._save(D.Hunt(env["ctx"]).path, {"last": now - 300, "items": [old], "ran": now - 300, "note": "", "baseline": [], "baseline_at": 1})
    queries = []

    class R:
        returncode, stdout, stderr = 0, "", ""

    def runner(argv, cwd=None):
        if argv[0] == "wevtutil":
            queries.append(argv[4])
        if argv[0] == str(exe):
            Path(argv[argv.index("--output") + 1]).write_text(HB_LINES[0], encoding="utf-8")
        return R()

    st = D.Hunt(env["ctx"], runner).run(now)
    assert "<= 86400000" in queries[0] and st["parser"] == D.HUNT_PARSER
    assert len(st["items"]) == 1 and st["items"][0]["proc"] == ""  # re-parsed, not the stale copy
