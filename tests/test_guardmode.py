"""Guard mode: what Guard blocks and freezes, when it starts by itself, Lockdown, All clear, the tool's risk, the
Telegram commands, and the SYSTEM helper's address ranges. Every address here is a documentation or made-up one."""

from __future__ import annotations

import copy
import ipaddress
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import Guard, ToolContext, build_registry
from jarvis.tools import guardmode as G
from jarvis.tools.registry import Risk

ATTACKER = "203.0.113.7"  # TEST-NET-3
HELPER = Path(__file__).resolve().parents[1] / "scripts" / "defense" / "guard_helper.ps1"


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    cfg = copy.deepcopy(DEFAULTS)
    ctx = ToolContext(workspace=tmp_path / "ws", allowed_roots=[tmp_path], data_dir=tmp_path / "data", cfg=cfg)
    gdir = tmp_path / "guard"
    (gdir / "requests").mkdir(parents=True)
    (gdir / "guard.ps1").write_text("# helper", encoding="utf-8")
    monkeypatch.setattr(G, "GUARD_DIR", gdir)
    monkeypatch.setattr(G, "_windows", lambda: True)
    woke: list[str] = []
    monkeypatch.setattr(G, "_wake", lambda name: woke.append(name) or True)
    monkeypatch.setattr(G, "_lock_screen", lambda: True)
    return dict(ctx=ctx, cfg=cfg, dir=gdir, woke=woke)


def _requests(gdir: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((gdir / "requests").glob("*.json"))]


def bait(pid=4242, path="C:\\Users\\me\\AppData\\Local\\Temp\\stealer.exe"):
    return {"kind": "bait", "level": "high", "ip": "", "pids": [pid], "procs": [path], "detail": "bait file Passwords.kdbx was opened"}


def test_targets_block_internet_addresses_and_freeze_programs_but_never_windows_or_jarvis():
    incs = [{"kind": "guessing", "level": "high", "ip": ATTACKER, "detail": "password guessing"},
            {"kind": "guessing", "level": "high", "ip": "192.168.1.44", "detail": "from home"},
            bait(),
            {"kind": "sigma", "level": "high", "pids": [700], "proc": "C:\\Windows\\System32\\lsass.exe", "detail": "x"},
            {"kind": "sigma", "level": "high", "pids": [os.getpid()], "proc": "C:\\x\\python.exe", "detail": "jarvis"},
            {"kind": "sigma", "level": "high", "pids": [812], "proc": "C:\\Windows\\System32\\cmd.exe <- C:\\Temp\\drop.exe", "detail": "y"}]
    ips, frozen = G.targets(incs)
    assert ips == [ATTACKER]
    assert sorted(p["pid"] for p in frozen) == [812, 4242]
    assert next(p for p in frozen if p["pid"] == 812)["path"] == "C:\\Windows\\System32\\cmd.exe"


def test_guard_asks_the_helper_and_tells_the_user(env):
    told: list[str] = []
    text = G.guard(env["ctx"], [bait(), {"kind": "guessing", "level": "high", "ip": ATTACKER, "detail": "guessing"}], told.append)
    assert _requests(env["dir"]) == [{"action": "guard", "at": pytest.approx(_requests(env["dir"])[0]["at"]), "ips": [ATTACKER],
                                     "pids": [{"pid": 4242, "name": "stealer.exe"}]}]
    assert env["woke"] and told == [text] and "GUARD MODE ON" in text and ATTACKER in text and "stealer.exe" in text and "/lockdown" in text
    s = G.status(env["ctx"])
    assert s["mode"] == "guard" and s["blocked"] == [ATTACKER] and s["frozen"][0]["pid"] == 4242 and s["installed"]


def test_a_process_id_is_only_sent_with_the_program_it_belongs_to():
    # Windows reuses process ids, so an id with no program name (or with several possible ones) is never frozen.
    two = {"kind": "bait", "level": "high", "pids": [11, 12], "procs": ["C:\\a\\one.exe", "C:\\b\\two.exe"], "detail": "x"}
    paired = {"kind": "sigma", "level": "high", "pids": [21], "pidpaths": [[21, "C:\\Temp\\drop.exe"]], "detail": "y"}
    bare = {"kind": "sigma", "level": "high", "pids": [31], "detail": "z"}
    ips, frozen = G.targets([two, paired, bare])
    assert [(p["pid"], p["path"]) for p in frozen] == [(21, "C:\\Temp\\drop.exe")]


def test_ending_a_frozen_program_checks_it_is_still_the_same_program(env):
    ran: list[str] = []
    G.guard(env["ctx"], [bait()])
    G.release(env["ctx"], 4242, "end", elevated=lambda c: ran.append(c) or (True, ""))
    assert "Get-Process -Id 4242" in ran[0] and "'stealer.exe'" in ran[0] and "left alone" in ran[0]
    assert ran[0].index("throw") < ran[0].index("Stop-Process")


def test_the_screen_drops_programs_the_helper_did_not_freeze(env, monkeypatch):
    G.guard(env["ctx"], [bait(), bait(pid=5151, path="C:\\Temp\\other.exe")])
    at = G.state(env["ctx"])["frozen"][0]["at"]
    stamp = __import__("datetime").datetime.fromtimestamp(at + 1).strftime("%Y-%m-%d %H:%M:%S")
    old = __import__("datetime").datetime.fromtimestamp(at - 600).strftime("%Y-%m-%d %H:%M:%S")
    log = [f"{old}   froze stealer.exe (pid 5151)",  # an older run: doesn't count
           f"{stamp}   froze stealer (pid 4242)", f"{stamp}   pid 5151 is now python.exe, not other.exe: left alone"]
    monkeypatch.setattr(G, "helper_log", lambda lines=12: log)
    s = G.status(env["ctx"])
    assert [(p["pid"], p["confirmed"]) for p in s["frozen"]] == [(4242, True)]
    assert G.state(env["ctx"])["frozen"][0]["pid"] == 4242 and len(G.state(env["ctx"])["frozen"]) == 1


def test_guard_without_the_helper_says_how_to_install_it(env, monkeypatch):
    monkeypatch.setattr(G, "GUARD_DIR", env["dir"] / "nowhere")
    text = G.guard(env["ctx"], [bait()])
    assert "couldn't act" in text and "setup_guard_mode.ps1" in text and G.status(env["ctx"])["frozen"] == []


def test_alarms_leave_guard_alone_until_the_helper_is_installed(env, monkeypatch):
    monkeypatch.setattr(G, "GUARD_DIR", env["dir"] / "nowhere")
    told: list[str] = []
    assert G.on_alarms(env["ctx"], [bait()], told.append) is None and not told


def test_a_missed_wake_up_still_works_within_two_minutes(env, monkeypatch):
    monkeypatch.setattr(G, "_wake", lambda name: False)
    assert "within 2 minutes" in G.guard(env["ctx"], [bait()]) and _requests(env["dir"])


def test_guard_starts_by_itself_only_for_new_high_alarms(env):
    told: list[str] = []
    ctx = env["ctx"]
    assert G.on_alarms(ctx, [{**bait(), "level": "medium"}], told.append) is None
    assert G.on_alarms(ctx, [{"kind": "scan", "level": "high", "ip": ATTACKER}], told.append) is None  # scans: the firewall already drops them
    assert G.on_alarms(ctx, [{**bait(), "known": True}], told.append) is None
    assert G.on_alarms(ctx, [{**bait(), "dismissed": True}], told.append) is None
    assert not told and not _requests(env["dir"])
    env["cfg"]["defense"]["guard"] = "manual"
    assert G.on_alarms(ctx, [bait()], told.append) is None
    env["cfg"]["defense"]["guard"] = "auto"
    assert "GUARD MODE ON" in G.on_alarms(ctx, [bait()], told.append) and len(told) == 1


def test_alerts_start_guard_mode(env, monkeypatch):
    from jarvis.tools import defense as D

    w = D.Watch(env["ctx"], runner=lambda h: {"bait": [{"t": "2099-01-01T00:00:00Z", "file": "C:\\Users\\me\\Documents\\Passwords.kdbx",
                                                         "user": "me", "pid": 4242, "process": "C:\\Temp\\stealer.exe"}]},
                firewall=lambda cfg: ("", "test.log"), lookup=D.Lookup(env["ctx"].data_dir / "ip.json", False, lambda ip: {}))
    monkeypatch.setattr(D, "_iso", lambda s: __import__("time").time())
    D._WATCH[id(env["ctx"])] = w
    try:
        told: list[str] = []
        D.Alerts(env["ctx"], told.append).check()
    finally:
        D._WATCH.pop(id(env["ctx"]), None)
    assert len(told) == 2 and "bait" in told[0].lower()
    assert "GUARD MODE ON" in told[1] and _requests(env["dir"])[0]["pids"] == [{"pid": 4242, "name": "stealer.exe"}]


def test_lockdown_cuts_the_internet_and_locks_the_screen(env):
    out = G.lockdown(env["ctx"])
    assert [r["action"] for r in _requests(env["dir"])] == ["lockdown"]
    assert "Telegram" in out and "screen is locked" in out and G.status(env["ctx"])["mode"] == "lockdown"
    assert "All clear" in G.calm(env["ctx"]) and G.status(env["ctx"])["mode"] == "lockdown"  # calm can't lift it


def test_all_clear_and_releasing_a_program_go_through_the_admin_prompt(env):
    ran: list[str] = []
    G.guard(env["ctx"], [bait()])
    G.lockdown(env["ctx"])
    assert G.all_clear(env["ctx"], elevated=lambda c: (False, "the admin prompt was refused")).startswith("ERROR")
    assert G.status(env["ctx"])["mode"] == "lockdown"
    out = G.all_clear(env["ctx"], elevated=lambda c: ran.append(c) or (True, ""))
    assert "internet is back" in out and "1 program(s) are still frozen" in out and "JARVIS lockdown" in ran[0]
    assert G.status(env["ctx"])["mode"] == "watch"
    assert G.release(env["ctx"], 999, "end", elevated=lambda c: (True, "")).startswith("ERROR")  # not one Guard froze
    assert G.release(env["ctx"], 4242, "resume", elevated=lambda c: ran.append(c) or (True, "")).startswith("Resumed")
    assert "NtResumeProcess" in ran[-1] and "4242" in ran[-1] and G.status(env["ctx"])["frozen"] == []


def test_the_tool_asks_except_for_status(env):
    reg = build_registry(env["cfg"])
    tool = reg.get("guard_mode")
    assert tool and tool.never_auto
    assert tool.risk_fn({"action": "status"}, env["ctx"]) == Risk.SAFE
    assert all(tool.risk_fn({"action": a}, env["ctx"]) == Risk.CONFIRM for a in ("guard", "lockdown", "calm", "all_clear", "end"))
    asked: list[str] = []
    guard = Guard(env["ctx"], lambda s: asked.append(s) or False, env["ctx"].data_dir / "log.jsonl", auto_approve={"guard_mode"})
    assert guard.run(tool, {"action": "lockdown"}).startswith("DENIED") and asked and not _requests(env["dir"])
    from jarvis.dashboard.apps import APP_FOR

    assert APP_FOR["guard_mode"] == "defense"


def test_defense_screen_carries_guard_status(env):
    from jarvis.tools import defense as D

    w = D.Watch(env["ctx"], runner=lambda h: {}, firewall=lambda cfg: ("", "t"), lookup=D.Lookup(env["ctx"].data_dir / "ip.json", False, lambda ip: {}))
    D._WATCH[id(env["ctx"])] = w
    try:
        (env["dir"] / "log.txt").write_text("2026-12-18 10:00:00 request x: guard\n", encoding="utf-8")
        g = D.status(env["ctx"])["guard"]
    finally:
        D._WATCH.pop(id(env["ctx"]), None)
    assert g["mode"] == "watch" and g["installed"] and g["setting"] == "auto" and g["log"][-1].endswith("guard")


def test_telegram_commands_go_straight_to_guard_mode(env):
    from jarvis.dashboard import telegram as T

    sent: list[str] = []
    added: list[str] = []

    class Core:
        agent = type("A", (), {"ctx": env["ctx"]})()

        def add(self, role, text, **kw):
            added.append(text)

    tg = T.Telegram.__new__(T.Telegram)
    tg.core = Core()
    tg.send = lambda cid, text: sent.append(text)
    tg._guard(1, "/lockdown")
    assert "Lockdown on" in sent[-1] and added and _requests(env["dir"])[0]["action"] == "lockdown"
    tg._guard(1, "/allclear")
    assert "on the PC itself" in sent[-1] and G.status(env["ctx"])["mode"] == "lockdown"
    tg._guard(1, "/guard")
    assert sent[-1].startswith("Guard mode: lockdown")
    assert "/lockdown" in T.HELP


# ---------------- the SYSTEM helper (PowerShell) ----------------
TELEGRAM = ["91.108.56.1", "149.154.167.220", "185.76.151.5", "95.161.64.9", "2001:67c:4e8::a", "2001:b28:f23d::a", "2a0a:f280::1"]


def test_helper_script_never_undoes_and_checks_what_it_is_given():
    s = HELPER.read_text(encoding="utf-8")
    assert "Remove-NetFirewallRule" in s and "NtResumeProcess" not in s and "Stop-Process" not in s
    assert "TryParse" in s and "$Protected" in s and "ReparsePoint" in s and "65536" in s
    for name in ("lsass", "csrss", "winlogon", "msmpeng", "svchost"):
        assert f"'{name}'" in s


PWSH = shutil.which("pwsh") or (Path("/tmp/pwsh/pwsh") if Path("/tmp/pwsh/pwsh").exists() else None)


@pytest.mark.skipif(PWSH is None, reason="PowerShell isn't installed here")
def test_helper_lockdown_ranges_keep_home_and_telegram_and_block_the_rest(tmp_path):
    script = (f". '{HELPER}' -Test; $k = Keep-List; "
              "((Outside $k 32) + (Outside $k 128)) -join \"`n\"")
    out = subprocess.run([str(PWSH), "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    ranges = []
    for line in out.stdout.split():
        a, b = line.split("-")
        ranges.append((ipaddress.ip_address(a), ipaddress.ip_address(b)))

    def blocked(ip: str) -> bool:
        x = ipaddress.ip_address(ip)
        return any(a.version == x.version and a <= x <= b for a, b in ranges)

    for ip in ["8.8.8.8", ATTACKER, "198.51.100.23", "1.1.1.1", "223.255.255.1", "2001:db8::1", "2606:4700::1"]:
        assert blocked(ip), ip
    for ip in TELEGRAM + ["192.168.1.1", "10.0.0.5", "172.20.0.1", "127.0.0.1", "169.254.1.1", "100.64.0.1", "224.0.0.251",
                          "::1", "fe80::1", "fd00::1", "ff02::1"]:
        assert not blocked(ip), ip


@pytest.mark.skipif(PWSH is None, reason="PowerShell isn't installed here")
def test_helper_refuses_bad_addresses():
    script = (f". '{HELPER}' -Test; $k = Keep-List; "
              "foreach ($s in '1.2.3.4; Remove-Item C:\\', '999.1.1.1', '', '::ffff:192.168.1.1', '149.154.167.220', '" + ATTACKER + "') {"
              " $ip = Parse-Ip $s; if (-not $ip) { 'bad' } elseif (In-List $ip $k) { 'kept' } else { 'block ' + $ip } }")
    out = subprocess.run([str(PWSH), "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=120)
    assert out.stdout.split("\n")[:6] == ["bad", "bad", "bad", "kept", "kept", f"block {ATTACKER}"], out.stdout + out.stderr


def test_helper_ranges_in_python_match_the_builtin_list():
    s = HELPER.read_text(encoding="utf-8")
    text = re.search(r"\$Telegram = [^\n]+\n[^\n]+", s).group(0)
    nets = [ipaddress.ip_network(x) for x in re.findall(r"'([0-9a-fA-F:.]+/\d+)'", text)]
    for ip in TELEGRAM:
        assert any(ipaddress.ip_address(ip) in n for n in nets), ip


@pytest.mark.skipif(PWSH is None or shutil.which("sleep") is None, reason="PowerShell isn't installed here")
def test_helper_leaves_alone_a_process_id_that_now_runs_another_program():
    p = subprocess.Popen(["sleep", "60"])
    try:
        script = (f". '{HELPER}' -Test; function Say([string]$m) {{ Write-Output $m }}; "
                  f"Do-Guard ([pscustomobject]@{{ips=@(); pids=@([pscustomobject]@{{pid={p.pid}; name='stealer.exe'}}, "
                  f"[pscustomobject]@{{pid={p.pid}; name=''}})}})")
        out = subprocess.run([str(PWSH), "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=120)
        assert f"pid {p.pid} is now sleep.exe, not stealer.exe: left alone" in out.stdout, out.stdout + out.stderr
        assert "(no program name)" in out.stdout and "froze" not in out.stdout
        assert p.poll() is None  # untouched
    finally:
        p.kill()
