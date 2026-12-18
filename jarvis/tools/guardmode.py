"""Guard mode: when a real attack is detected, defend this PC. Strictly defensive: nothing here touches the other side.

Two steps:
- Guard (automatic on a new high alarm, `defense.guard: auto`): block the attacker's internet address in the
  firewall, freeze (suspend) the program the alarm names, and tell you in the chat and on Telegram.
- Lockdown (only when you say so: Telegram /lockdown, the Defense screen, or asking JARVIS): every internet
  connection in and out is blocked except Telegram's own addresses (so your phone still reaches JARVIS) and your
  home network, and the screen locks.

The firewall and freezing need administrator rights, which JARVIS (your normal account) doesn't have. A one-time
admin script (scripts/defense/setup_guard_mode.ps1) installs a small helper that Windows runs as SYSTEM. JARVIS
asks it by dropping a request file and writing one Application-log event; the helper only knows three fixed
actions (block addresses, freeze programs, lock down) and checks every value it is given.

Lifting a lockdown and ending or resuming a frozen program always go through Windows' own admin prompt (UAC), on
this PC. That is on purpose: anything running as you, an intruder too, can drop a request file, so the helper
never accepts "all clear" from one.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import platform
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from .registry import Registry, Risk, Tool, ToolContext, params

log = logging.getLogger(__name__)

GUARD_DIR = Path(r"C:\ProgramData\JarvisDefense\guard")
EVENT_SOURCE, EVENT_ID = "JarvisGuard", 7700
LOCKDOWN_RULE = "JARVIS lockdown"
# Windows' own processes: freezing one would hang the PC. The helper refuses these too.
PROTECTED = {"system", "idle", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe",
             "svchost.exe", "msmpeng.exe", "nissrv.exe", "securityhealthservice.exe", "mpdefendercoreservice.exe", "dwm.exe",
             "fontdrvhost.exe", "sysmon64.exe", "explorer.exe", "lsaiso.exe", "memcompression"}
LATE = "the helper acts within 2 minutes"
TRIGGERS = {"bait", "wiped", "tamper", "sigma", "guessing", "threat", "trail", "ids"}


def conf(cfg: dict) -> dict:
    return cfg.get("defense") or {}


def mode_setting(cfg: dict) -> str:
    m = str(conf(cfg).get("guard", "auto")).lower()
    return m if m in ("auto", "manual", "off") else "auto"


def _windows() -> bool:
    return platform.system() == "Windows"


def installed() -> bool:
    return (GUARD_DIR / "guard.ps1").exists() and (GUARD_DIR / "requests").is_dir()


def _path(ctx: ToolContext) -> Path:
    p = Path(ctx.data_dir) / "security" / "defense"
    p.mkdir(parents=True, exist_ok=True)
    return p / "guard.json"


def state(ctx: ToolContext) -> dict:
    try:
        d = json.loads(_path(ctx).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d.setdefault("mode", "watch")  # watch | guard | lockdown
    d.setdefault("frozen", [])
    d.setdefault("blocked", [])
    d.setdefault("history", [])
    return d


def _save(ctx: ToolContext, d: dict) -> None:
    d["history"] = d.get("history", [])[-50:]
    tmp = _path(ctx).with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    tmp.replace(_path(ctx))


def _note(d: dict, text: str) -> None:
    d.setdefault("history", []).append({"t": time.time(), "what": text})


# ---------------------------------------------------------------- talking to the SYSTEM helper
def send_request(action: str, sender: Callable[[str], bool] | None = None, **data: Any) -> tuple[bool, str]:
    """Drop a request file for the SYSTEM helper and wake it with one Application-log event."""
    if not _windows():
        return False, "Guard mode works on Windows only"
    if not installed():
        return False, "the Guard helper isn't installed (run scripts/defense/setup_guard_mode.ps1 as administrator)"
    body = json.dumps({"action": action, "at": time.time(), **data})
    name = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
    req = GUARD_DIR / "requests"
    try:
        (req / f"{name}.tmp").write_text(body, encoding="utf-8")
        (req / f"{name}.tmp").replace(req / f"{name}.json")
    except OSError as e:
        return False, f"couldn't write the request ({type(e).__name__})"
    # If the wake-up event fails, the helper's 2-minute check still picks the request up.
    return True, "" if (sender or _wake)(name) else LATE


def _wake(name: str) -> bool:
    """Write the one Application-log event the helper's task waits for. Straight through Windows' event API: the
    PowerShell way (Write-EventLog) searches every log for the source first and can trip over the Security log."""
    try:
        adv = ctypes.windll.advapi32  # type: ignore[attr-defined]
        adv.RegisterEventSourceW.restype = ctypes.c_void_p
        adv.RegisterEventSourceW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        adv.ReportEventW.argtypes = [ctypes.c_void_p, ctypes.c_ushort, ctypes.c_ushort, ctypes.c_ulong, ctypes.c_void_p,
                                     ctypes.c_ushort, ctypes.c_ulong, ctypes.POINTER(ctypes.c_wchar_p), ctypes.c_void_p]
        adv.DeregisterEventSource.argtypes = [ctypes.c_void_p]
        h = adv.RegisterEventSourceW(None, EVENT_SOURCE)
        if h:
            try:
                msg = (ctypes.c_wchar_p * 1)(f"request {name}")
                if adv.ReportEventW(h, 4, 0, EVENT_ID, None, 1, 0, msg, None):  # 4 = information
                    return True
            finally:
                adv.DeregisterEventSource(h)
    except Exception as e:
        log.info("event API failed: %s", e)
    cmd = (f"Write-EventLog -LogName Application -Source {EVENT_SOURCE} -EventId {EVENT_ID} -EntryType Information "
           f"-Message 'request {name}'")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True, text=True,
                           timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _lock_screen() -> bool:
    if platform.system() != "Windows":
        return False
    try:
        return bool(ctypes.windll.user32.LockWorkStation())  # type: ignore[attr-defined]
    except Exception:
        return False


# ---------------------------------------------------------------- the two steps
def _exe(path: str) -> str:
    return Path(path.replace("\\", "/")).name.lower()


def targets(incidents: list[dict]) -> tuple[list[str], list[dict]]:
    """Internet addresses to block and programs to freeze, from the alarms that set Guard off."""
    from .defense import local_kind, valid_ip

    ips = sorted({i["ip"] for i in incidents if i.get("ip") and valid_ip(i["ip"]) and not local_kind(i["ip"])})
    me = {os.getpid(), os.getppid()}
    procs: dict[int, dict] = {}
    for i in incidents:
        pairs = [tuple(x) for x in i.get("pidpaths") or []]
        if not pairs:  # older incidents: only when there is exactly one program to pair the ids with
            names = i.get("procs") or ([i["proc"]] if i.get("proc") else [])
            pairs = [(pid, names[0].split(" <- ")[0]) for pid in i.get("pids") or []] if len(names) == 1 else []
        for pid, path in pairs:
            # Only with the program's name: the helper checks that this pid still runs that program.
            if isinstance(pid, int) and pid > 4 and pid not in me and path:
                procs[pid] = {"pid": pid, "path": path, "why": (i.get("detail") or "")[:120]}
    frozen = [p for p in procs.values() if _exe(p["path"]) not in PROTECTED]
    return ips, frozen


def guard(ctx: ToolContext, incidents: list[dict], tell: Callable[[str], None] | None = None,
          sender: Callable[[str], bool] | None = None) -> str:
    """Step one: block the addresses, freeze the programs, tell the user. Safe to repeat."""
    ips, frozen = targets(incidents)
    d = state(ctx)
    ok, why = (True, "")
    if ips or frozen:
        ok, why = send_request("guard", sender, ips=ips, pids=[{"pid": p["pid"], "name": _exe(p["path"])} for p in frozen])
    if d["mode"] != "lockdown":
        d["mode"] = "guard"
    d["since"] = d.get("since") or time.time()
    d["blocked"] = sorted(set(d["blocked"]) | set(ips)) if ok else d["blocked"]
    known = {p["pid"] for p in d["frozen"]}
    d["frozen"] += [p | {"at": time.time()} for p in frozen if p["pid"] not in known] if ok else []
    d["asked"] = time.time()
    did = []
    if ips and ok:
        did.append("blocked " + ", ".join(ips))
    if frozen and ok:
        did.append("froze " + ", ".join(f"{Path(p['path'].replace(chr(92), '/')).name or '?'} (pid {p['pid']})" for p in frozen))
    if not ok:
        did.append(f"couldn't act: {why}")
    elif why == LATE and did:
        did[-1] += f" ({LATE})"
    _note(d, "Guard on: " + ("; ".join(did) or "nothing to block or freeze, watching closely"))
    _save(ctx, d)
    text = ("GUARD MODE ON\n" + "\n".join(f"- {i.get('detail', '')[:160]}" for i in incidents[:4])
            + ("\nI " + "; ".join(did) + "." if did else "\nNothing to block or freeze; I'm watching closely.")
            + "\nReply /lockdown to cut the internet (Telegram stays) and lock the screen, or /calm if this is you.")
    if tell:
        tell(text)
    return text


def lockdown(ctx: ToolContext, sender: Callable[[str], bool] | None = None, lock: Callable[[], bool] | None = None) -> str:
    """Step two (only when the user says so): cut the internet except Telegram and home, lock the screen."""
    ok, why = send_request("lockdown", sender)
    if not ok:
        return f"ERROR: Lockdown didn't start: {why}"
    locked = (lock or _lock_screen)()
    d = state(ctx)
    d.update(mode="lockdown", since=d.get("since") or time.time(), lockdown_at=time.time())
    _note(d, "Lockdown: internet cut except Telegram and the home network" + (", screen locked" if locked else ""))
    _save(ctx, d)
    return ("Lockdown on: every internet connection in and out is blocked except Telegram and your home network"
            + (f" ({LATE})" if why == LATE else "") + (", and the screen is locked." if locked else ".") + " To lift it, use All clear on this PC (Windows asks for admin).")


def calm(ctx: ToolContext) -> str:
    """Back to watching, without undoing anything (blocked addresses stay blocked, frozen programs stay frozen)."""
    d = state(ctx)
    if d["mode"] == "lockdown":
        return "Lockdown is on. Lift it with All clear on this PC (Windows asks for admin)."
    d["mode"] = "watch"
    d.pop("since", None)
    _note(d, "Back to watching (you said it was you)")
    _save(ctx, d)
    return "OK, back to watching. Blocked addresses and frozen programs stay as they are; see Apps > Defense."


def _elevated(command: str) -> tuple[bool, str]:
    from .defense import _elevated as run

    return run(command)


def all_clear(ctx: ToolContext, elevated: Callable[[str], tuple[bool, str]] | None = None) -> str:
    """Lift a lockdown: remove its firewall rules. Windows' admin prompt confirms it is really you, on this PC."""
    ok, why = (elevated or _elevated)(f"Get-NetFirewallRule -DisplayName '{LOCKDOWN_RULE}*' -ErrorAction SilentlyContinue | Remove-NetFirewallRule")
    if not ok:
        return f"ERROR: Lockdown is still on: {why}"
    d = state(ctx)
    d["mode"] = "watch"
    d.pop("since", None)
    d.pop("lockdown_at", None)
    _note(d, "All clear: lockdown lifted")
    _save(ctx, d)
    left = len(d["frozen"])
    return "All clear: the internet is back." + (f" {left} program(s) are still frozen; end or resume them in Apps > Defense." if left else "")


RESUME_PS = ("Add-Type -Namespace JG -Name N -MemberDefinition '[DllImport(\"ntdll.dll\")] public static extern int NtResumeProcess(IntPtr h);'; "
             "$p = Get-Process -Id {pid} -ErrorAction Stop; [JG.N]::NtResumeProcess($p.Handle) | Out-Null")


def release(ctx: ToolContext, pid: int, how: str, elevated: Callable[[str], tuple[bool, str]] | None = None) -> str:
    """End or resume a program Guard froze. Windows asks for admin."""
    pid = int(pid)
    d = state(ctx)
    entry = next((p for p in d["frozen"] if int(p["pid"]) == pid), None)
    if not entry:
        return f"ERROR: Guard didn't freeze a program with pid {pid}."
    exe = re.sub(r"[^\w.\- ]", "", _exe(entry.get("path") or ""))
    # Windows reuses process ids: end it only if the id still runs the program Guard froze.
    check = (f"$p = Get-Process -Id {pid} -ErrorAction Stop; "
             f"if ('{exe}' -and ($p.ProcessName + '.exe').ToLower() -ne '{exe}') {{ throw ('pid {pid} is now ' + $p.ProcessName + ', not {exe}: left alone') }}; ")
    cmd = check + f"Stop-Process -Id {pid} -Force" if how == "end" else RESUME_PS.format(pid=pid)
    ok, why = (elevated or _elevated)(cmd)
    if not ok and "Cannot find a process" not in why:
        return f"ERROR: {why}"
    d["frozen"] = [p for p in d["frozen"] if int(p["pid"]) != pid]
    _note(d, f"{'Ended' if how == 'end' else 'Resumed'} {Path(entry['path'].replace(chr(92), '/')).name or pid} (pid {pid})")
    _save(ctx, d)
    return f"{'Ended' if how == 'end' else 'Resumed'} {entry['path'] or pid}."


def on_alarms(ctx: ToolContext, new: list[dict], tell: Callable[[str], None]) -> str | None:
    """Called by the alert loop with the alarms it is about to report. A new high one starts Guard (setting auto)."""
    if mode_setting(ctx.cfg) != "auto" or not _windows() or not installed():
        return None  # not set up: the alarm itself already went out, and the Defense screen says how to set it up
    hot = [i for i in new if i.get("level") == "high" and i.get("kind") in TRIGGERS and not i.get("known") and not i.get("dismissed")]
    if not hot:
        return None
    return guard(ctx, hot, tell)


def helper_log(lines: int = 12) -> list[str]:
    """The helper's own record of what it did (it runs as SYSTEM, so this is the proof it acted)."""
    try:
        return (GUARD_DIR / "log.txt").read_text(encoding="utf-8-sig", errors="replace").splitlines()[-lines:]
    except OSError:
        return []


def _reconcile(ctx: ToolContext, d: dict, log_lines: list[str]) -> None:
    """Drop frozen entries the helper never froze (already gone, now another program, refused)."""
    from datetime import datetime

    keep, changed = [], False
    for p in d["frozen"]:
        verdict = None
        for line in log_lines:
            if f"pid {p['pid']}" not in line and f"pid '{p['pid']}'" not in line:
                continue
            try:
                t = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").timestamp()
            except ValueError:
                continue
            if t >= float(p.get("at", 0)) - 5:
                verdict = "froze" if " froze " in line else "no"
        if verdict == "no":
            changed = True
            _note(d, f"The helper didn't freeze pid {p['pid']} (gone or another program by then)")
        else:
            keep.append({**p, "confirmed": verdict == "froze"})
    if changed:
        d["frozen"] = keep
        _save(ctx, d)
    else:
        d["frozen"] = keep


def status(ctx: ToolContext) -> dict:
    d = state(ctx)
    if d["frozen"]:
        _reconcile(ctx, d, helper_log(200))
    return {"log": helper_log(),"mode": d["mode"], "since": d.get("since"), "frozen": d["frozen"], "blocked": d["blocked"],
            "history": d["history"][-8:], "installed": installed(), "setting": mode_setting(ctx.cfg),
            "setup": "scripts/defense/setup_guard_mode.ps1"}


def guard_mode(ctx: ToolContext, action: str = "status", pid: int = 0) -> str:
    if action == "status":
        s = status(ctx)
        return (f"Guard mode: {s['mode']} (setting {s['setting']}, helper {'installed' if s['installed'] else 'not installed'}). "
                f"Frozen: {len(s['frozen'])}. Blocked: {', '.join(s['blocked']) or 'none'}.")
    if action == "guard":
        return guard(ctx, [{"detail": "you asked for Guard mode", "level": "high"}])
    if action == "lockdown":
        return lockdown(ctx)
    if action == "calm":
        return calm(ctx)
    if action == "all_clear":
        return all_clear(ctx)
    if action in ("resume", "end"):
        return release(ctx, pid, action)
    return "ERROR: action is status, guard, lockdown, calm, all_clear, resume or end."


def register(reg: Registry) -> None:
    reg.add(Tool("guard_mode", "Defend this PC during an attack (never acts against the other side). status; guard (block the "
                 "attacker's address, freeze the program); lockdown (cut the internet except Telegram and the home network, "
                 "lock the screen); calm (back to watching); all_clear (lift a lockdown, Windows asks for admin); resume or end "
                 "a frozen program by pid. Only when the user asks.",
                 params(["action"], action={"type": "string", "enum": ["status", "guard", "lockdown", "calm", "all_clear", "resume", "end"]},
                        pid={"type": "integer"}),
                 guard_mode, risk=Risk.CONFIRM, never_auto=True,
                 risk_fn=lambda a, c=None: Risk.SAFE if a.get("action", "status") == "status" else Risk.CONFIRM,
                 describe=lambda a: f"Guard mode: {a.get('action', 'status')}" + (f" pid {a['pid']}" if a.get("pid") else "")))
