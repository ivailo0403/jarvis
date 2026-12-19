"""Everything JARVIS knows about one Defense warning, for the screen's Info button.

The Defense screen lists incidents; this gathers what is behind one of them: every raw record (firewall drops,
failed sign-ins, Sigma hits with all their event fields, bait-file reads, Maltrail/Suricata hits, Defender's
report), the other side's address (place, network, reverse DNS, what else it did, whether it is blocked), every
program involved (where it is, its size, SHA-256, signature, whether it runs now, its parent and connections),
files and registry keys touched, accounts used, what Guard did, and a timeline of everything nearby.

Read-only and local: nothing here is sent anywhere. The links at the end (AbuseIPDB, VirusTotal...) are only
opened if the user clicks them.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import platform
import re
import socket
import subprocess
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from .registry import ToolContext

log = logging.getLogger(__name__)

MAX_ROWS = 200  # raw records shown per warning
MAX_PROGRAMS = 8
HASH_LIMIT = 300 * 1024 * 1024  # bigger files aren't hashed (it would take too long)
NEAR = 600  # the timeline shows what happened this many seconds around the warning

LOGON_TYPES = {"2": "at the keyboard", "3": "over the network (file sharing, SMB)", "4": "batch job", "5": "service",
               "7": "unlocking the screen", "8": "over the network, password in clear text", "9": "with other credentials (runas /netonly)",
               "10": "by Remote Desktop", "11": "with cached credentials"}
KIND_HELP = {
    "scan": ("Someone tried many ports on this PC in a short time, looking for an open door. The firewall dropped the packets.",
             "Usually harmless background noise from the internet. Block the address if it keeps coming back, and keep unused ports closed."),
    "blocked": ("Packets from this address were dropped by the firewall.",
                "Nothing got in. Only worth a look if the same address shows up a lot."),
    "login": ("Someone tried to sign in to this PC with a wrong password.",
              "If it wasn't you, check the account names tried and where it came from."),
    "guessing": ("Many wrong passwords in a few minutes: someone is guessing passwords.",
                 "Block the address, make sure the account names tried have strong passwords, and turn off remote sign-in you don't use."),
    "threat": ("Microsoft Defender found malware.", "Check that Defender removed it (Action). Run a full scan if it says the action may have failed."),
    "inbound": ("A program on this PC accepted a connection from the internet.", "Fine if you run a server on purpose; otherwise close that program or block the port."),
    "outgoing": ("A program in an unusual place, or on a port remote-control tools like, is talking to the internet.",
                 "Check the program below: where it is, whether it is signed, and what it talks to."),
    "sigma": ("A Sigma rule (a pattern of known attacker behaviour) matched an event in Windows' logs.",
              "Read the event fields below: which program did what, started by whom. Mark it normal only if you know the program."),
    "wiped": ("A Windows event log was erased. Intruders do this to hide their tracks.", "If you didn't clear it yourself, treat the PC as compromised."),
    "tamper": ("A protection was switched off (Sysmon or Defender).", "Turn it back on. If you didn't switch it off, something on the PC did."),
    "bait": ("A bait file was opened. Nobody has a reason to open these files, so whoever did is probably looking for passwords.",
             "Check the program below. If you don't know it, keep it frozen and run a full Defender scan."),
    "trail": ("This PC talked to an address or domain on a list of known-bad ones (Maltrail).",
              "Check which program made the connection. Reputation lists can be wrong for shared services."),
    "ids": ("Suricata on the sensor box saw network traffic that matches a known attack signature.", "Check the devices involved and the signature below."),
}
ODD_PLACE = re.compile(r"\\(appdata\\local\\temp|temp|downloads|users\\public|\$recycle\.bin|programdata)\\", re.I)
FIELD_FILES = ("TargetFilename", "TgtFile", "File", "ImageLoaded", "ScriptPath", "Path", "ObjectName")
FIELD_KEYS = ("TargetObject", "RegKey", "Key")
FIELD_USERS = ("User", "SubjectUserName", "TargetUserName", "AccountName", "SrcUser", "TgtUser")
FIELD_PROCS = ("Image", "Proc", "SrcProc", "TgtProc", "ParentImage", "ParentProc", "TargetImage", "SourceImage")
FIELD_IPS = ("DestinationIp", "SourceIp", "DstIP", "SrcIP", "IpAddress", "SrcIp", "TgtIp")


# ---------------------------------------------------------------- small helpers
def _exe(path: str) -> str:
    return Path(str(path).replace("\\", "/")).name


def _iso(t) -> float:
    from .defense import _iso as iso

    return t if isinstance(t, (int, float)) else iso(str(t or ""))


def _rdns(ip: str, timeout: float = 2.0) -> str:
    """The address's reverse DNS name, or "" (with a time limit: some addresses never answer)."""
    out: list[str] = []

    def ask():
        try:
            out.append(socket.gethostbyaddr(ip)[0])
        except (OSError, UnicodeError):
            pass

    th = threading.Thread(target=ask, daemon=True)
    th.start()
    th.join(timeout)
    return out[0] if out else ""


def _sha256(path: Path) -> str:
    try:
        if path.stat().st_size > HASH_LIMIT:
            return ""
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def _signatures(paths: list[str]) -> dict[str, dict]:
    """Authenticode signature of each file (Windows only): status, who signed it, who vouched for the signer."""
    if platform.system() != "Windows" or not paths:
        return {}
    script = ("$ErrorActionPreference='SilentlyContinue'; $env:JD_PATHS -split '\\|' | Where-Object { $_ } | ForEach-Object { "
              "$s = Get-AuthenticodeSignature -LiteralPath $_; [ordered]@{ path = $_; status = \"$($s.Status)\"; "
              "signer = \"$($s.SignerCertificate.Subject)\"; issuer = \"$($s.SignerCertificate.Issuer)\"; "
              "until = \"$($s.SignerCertificate.NotAfter)\" } } | ConvertTo-Json -Compress")
    import os

    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True,
                           timeout=30, env={**os.environ, "JD_PATHS": "|".join(paths)},
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        got = json.loads(r.stdout.strip() or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    got = got if isinstance(got, list) else [got]
    return {str(g.get("path", "")).lower(): g for g in got if isinstance(g, dict)}


def _running(paths: list[str]) -> dict[str, list[dict]]:
    """Processes running each program right now: pid, command line, user, start, parents, connections."""
    try:
        import psutil
    except ImportError:
        return {}
    want = {p.lower(): p for p in paths}
    names = {_exe(p).lower() for p in paths}
    out: dict[str, list[dict]] = {}
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            exe = str(proc.info.get("exe") or "")
            if exe.lower() not in want and not (not exe and str(proc.info.get("name") or "").lower() in names):
                continue
            key = want.get(exe.lower()) or next(p for p in paths if _exe(p).lower() == str(proc.info.get("name")).lower())
            with proc.oneshot():
                parents = []
                for par in proc.parents()[:4]:
                    try:
                        parents.append({"pid": par.pid, "name": par.name(), "path": par.exe()})
                    except (psutil.Error, OSError):
                        parents.append({"pid": par.pid, "name": "?", "path": ""})
                try:
                    conns = [{"remote": f"{c.raddr.ip}:{c.raddr.port}", "status": c.status} for c in proc.net_connections(kind="inet") if c.raddr][:20]
                except (psutil.Error, OSError, AttributeError):
                    conns = []
                try:
                    user = proc.username()
                except (psutil.Error, OSError):
                    user = ""
                try:
                    cmd = " ".join(proc.cmdline())[:1500]
                except (psutil.Error, OSError):
                    cmd = ""
                status = proc.status()
                out.setdefault(key, []).append({"pid": proc.pid, "cmdline": cmd, "user": user, "started": proc.create_time(),
                                                "status": status, "parents": parents, "connections": conns})
        except (psutil.Error, OSError, StopIteration):
            continue
    return out


def _links_ip(ip: str) -> list[dict]:
    return [{"name": n, "url": u} for n, u in (
        ("AbuseIPDB (reports of abuse)", f"https://www.abuseipdb.com/check/{ip}"),
        ("VirusTotal", f"https://www.virustotal.com/gui/ip-address/{ip}"),
        ("GreyNoise (internet scanners)", f"https://viz.greynoise.io/ip/{ip}"),
        ("Shodan (what it runs)", f"https://www.shodan.io/host/{ip}"),
        ("Cisco Talos reputation", f"https://talosintelligence.com/reputation_center/lookup?search={ip}"),
        ("ipinfo.io", f"https://ipinfo.io/{ip}"))]


def _technique_link(tag: str) -> dict | None:
    m = re.search(r"\bt(\d{4})(?:\.(\d{3}))?\b", tag, re.I)
    if not m:
        return None
    tid = f"T{m.group(1)}" + (f".{m.group(2)}" if m.group(2) else "")
    return {"name": f"MITRE ATT&CK {tid}", "url": f"https://attack.mitre.org/techniques/T{m.group(1)}/" + (f"{m.group(2)}/" if m.group(2) else "")}


# ---------------------------------------------------------------- the records behind one incident
def _rows(i: dict, ev: dict) -> list[dict]:
    kind, ip, raw = i["kind"], i.get("ip") or "", ev.get("raw") or {}
    since = ev.get("since", 0)
    rows: list[dict] = []
    if kind in ("scan", "blocked"):
        rows = [{"t": d["t"], "protocol": d.get("proto", ""), "port": d.get("port", ""), "to": d.get("dst", ""), "what": "dropped by the firewall"}
                for d in ev.get("drops") or [] if d.get("ip") == ip and d["t"] >= since]
    elif kind in ("login", "guessing"):
        from .defense import valid_ip

        for e in raw.get("logins") or []:
            if (e.get("ip") == ip) if ip else not valid_ip(str(e.get("ip") or "")):
                t = _iso(e.get("t"))
                if t >= since:
                    rows.append({"t": t, "account": e.get("user", ""), "how": LOGON_TYPES.get(str(e.get("type")), f"type {e.get('type')}"),
                                 "computer": e.get("host", ""), "from": e.get("ip", ""), "port": e.get("port", "")})
    elif kind == "threat":
        for th in raw.get("threats") or []:
            t = _iso(th.get("t"))
            if abs(t - i["last"]) < 2 or str(th.get("name") or "") in i.get("detail", ""):
                rows.append({"t": t, "threat": th.get("name", ""), "severity": th.get("severity", ""),
                             "removed": str(th.get("action")).lower() == "true", "files": th.get("what", ""), "program": th.get("process", "")})
    elif kind in ("inbound", "outgoing"):
        rows = [{"t": i["last"], "program": c.get("name", ""), "pid": c.get("pid"), "path": c.get("path", ""),
                 "local": f"{c.get('local', '')}:{c.get('lport', '')}", "remote": f"{c.get('remote', '')}:{c.get('rport', '')}"}
                for c in raw.get("conns") or [] if str(c.get("remote")) == ip]
    elif kind == "bait":
        for b in raw.get("bait") or []:
            t = _iso(b.get("t"))
            if t >= since and str(b.get("file") or "") in i.get("detail", ""):
                rows.append({"t": t, "file": b.get("file", ""), "account": b.get("user", ""), "pid": b.get("pid"), "program": b.get("process", "")})
    elif kind == "wiped":
        rows = [{"t": _iso(w.get("t")), "log": w.get("log", "")} for w in raw.get("wiped") or [] if abs(_iso(w.get("t")) - i["last"]) < 2]
    elif kind == "tamper":
        rows = [{"t": i["last"], "sysmon": raw.get("sysmon", ""), "defender": raw.get("defender")}]
    elif kind == "sigma":
        for d in ev.get("sigma") or []:
            if d.get("rule") == i.get("rule"):
                r = {"t": d["t"], "level": d.get("level", ""), "log": d.get("channel", ""), "event_id": d.get("event", ""),
                     "record": d.get("record", ""), "program": d.get("proc", ""), "pid": d.get("pid") or "", "computer": d.get("computer", ""),
                     "summary": d.get("details", "")}
                if d.get("fields"):
                    r["fields"] = d["fields"]
                if d.get("extra"):
                    r["more_fields"] = d["extra"]
                rows.append(r)
    elif kind == "trail":
        from . import netsensors

        own = {t.lower() for t in netsensors.OWN_LOOKUPS}
        for h in ev.get("maltrail") or []:
            if str(h.get("trail") or "").lower() in own:
                continue
            if (h.get("trail") or "") == i.get("trail") or (not i.get("trail") and ip in (h.get("src"), h.get("dst"))):
                rows.append({"t": h["t"], "type": h.get("type", ""), "trail": h.get("trail", ""), "info": h.get("info", ""),
                             "list": h.get("ref", ""), "from": f"{h.get('src', '')}:{h.get('sport', '')}",
                             "to": f"{h.get('dst', '')}:{h.get('dport', '')}", "protocol": h.get("proto", ""), "sensor": h.get("sensor", "")})
    elif kind == "ids":
        for h in ev.get("suricata") or []:
            if h.get("signature") == i.get("rule"):
                rows.append({"t": h["t"], "signature": h.get("signature", ""), "id": h.get("sid", ""), "category": h.get("category", ""),
                             "from": f"{h.get('src', '')}:{h.get('sport', '')}", "to": f"{h.get('dst', '')}:{h.get('dport', '')}",
                             "protocol": h.get("proto", ""), "sensor": h.get("sensor", "")})
    rows.sort(key=lambda r: r.get("t") or 0, reverse=True)
    return rows


def _valid(ip) -> bool:
    try:
        ipaddress.ip_address(str(ip).split("%")[0])
        return True
    except ValueError:
        return False


def _gather(i: dict, rows: list[dict]) -> tuple[list[str], list[str], list[str], list[str], list[str]]:
    """Programs, files, registry keys, accounts and other addresses named anywhere in the incident or its records."""
    progs: list[str] = []
    files: list[str] = []
    keys: list[str] = []
    users: list[str] = []
    ips: list[str] = []

    def add(lst, v):
        v = str(v or "").strip()
        if v and v not in ("-", "?") and v not in lst:
            lst.append(v)

    for p in i.get("procs") or []:
        add(progs, p)
    for part in str(i.get("proc") or "").split(" <- "):
        add(progs, part)
    for pair in i.get("pidpaths") or []:
        add(progs, pair[1] if len(pair) > 1 else "")
    for r in rows:
        for k in ("program", "path"):
            for part in str(r.get(k) or "").split(" <- "):
                if "\\" in part or "/" in part:
                    add(progs, part)
        add(users, r.get("account"))
        add(files, r.get("file"))
        for f in str(r.get("files") or "").split(";"):
            add(files, re.sub(r"^\w+:_", "", f.strip()))
        for src in (r.get("fields") or {}, r.get("more_fields") or {}):
            for k, v in src.items():
                if k in FIELD_PROCS:
                    add(progs, v)
                elif k in FIELD_FILES:
                    add(files, v)
                elif k in FIELD_KEYS:
                    add(keys, v)
                elif k in FIELD_USERS:
                    add(users, v)
                elif k in FIELD_IPS and _valid(v):
                    add(ips, v)
    progs = [p for p in progs if "\\" in p or "/" in p or p.lower().endswith(".exe")]
    return progs, files, keys, users, ips


def _program_facts(paths: list[str], signer: Callable[[list[str]], dict], running: Callable[[list[str]], dict]) -> list[dict]:
    paths = paths[:MAX_PROGRAMS]
    sig = signer([p for p in paths if Path(p).exists()])
    live = running(paths)
    out = []
    for p in paths:
        f = Path(p)
        fact: dict = {"path": p, "name": _exe(p), "exists": False, "odd_place": bool(ODD_PLACE.search(p.replace("/", "\\") + "\\"))}
        try:
            st = f.stat()
            sha = _sha256(f)
            fact.update(exists=True, size=st.st_size, modified=st.st_mtime, created=getattr(st, "st_birthtime", st.st_ctime), sha256=sha)
            if sha:
                fact["links"] = [{"name": "VirusTotal (by file hash, the file is not uploaded)", "url": f"https://www.virustotal.com/gui/file/{sha}"}]
        except OSError:
            pass
        s = sig.get(p.lower())
        if s:
            fact["signature"] = {"status": s.get("status", ""), "signer": s.get("signer", ""), "issuer": s.get("issuer", ""), "valid_until": s.get("until", "")}
        fact["running"] = live.get(p, [])
        out.append(fact)
    return out


def _address(ctx: ToolContext, ip: str, i: dict, ev: dict, rdns: Callable[[str], str]) -> dict:
    from . import defense, guardmode

    w = defense.watch(ctx)
    raw = ev.get("raw") or {}
    info = {k: v for k, v in (w.lookup.info(ip, [1]) or {}).items() if not k.startswith("_")}
    drops = [d for d in ev.get("drops") or [] if d.get("ip") == ip]
    ports = Counter(str(d.get("port")) for d in drops)
    others = [{"kind": x["kind"], "what": defense.WHAT.get(x["kind"], x["kind"]), "level": x["level"], "count": x["count"],
               "last": x["last"], "key": x.get("key", "")}
              for x in ev.get("items") or [] if x.get("ip") == ip and x.get("key") != i.get("key")]
    blocked_rules = {r[len(defense.RULE_PREFIX):].split(" ")[0] for r in raw.get("blocked_rules") or []}
    try:
        g = guardmode.state(ctx)
    except Exception:
        g = {}
    try:
        version = ipaddress.ip_address(ip).version
    except ValueError:
        version = 0
    local = defense.local_kind(ip)
    return {"ip": ip, "version": version, "reverse_dns": rdns(ip) if ip else "", **info, "local": local or "",
            "blocked_by_you": ip in blocked_rules, "blocked_by_guard": ip in (g.get("blocked") or []),
            "firewall_drops": len(drops), "ports_tried": [{"port": p, "times": n} for p, n in ports.most_common(30)],
            "protocols": dict(Counter(d.get("proto", "") for d in drops)),
            "failed_signins": sum(1 for e in raw.get("logins") or [] if e.get("ip") == ip),
            "connected_now": [{"program": c.get("name", ""), "pid": c.get("pid"), "path": c.get("path", ""), "local_port": c.get("lport"),
                               "remote_port": c.get("rport")} for c in raw.get("conns") or [] if str(c.get("remote")) == ip],
            "on_bad_lists": sorted({f"{h.get('info', '')} ({h.get('ref', '')})" for h in ev.get("maltrail") or []
                                    if ip in (h.get("src"), h.get("dst"), h.get("trail"))})[:10],
            "other_warnings": others, "links": [] if local else _links_ip(ip)}


def _guard(ctx: ToolContext, i: dict, progs: list[str]) -> dict:
    from . import guardmode

    try:
        g = guardmode.state(ctx)
    except Exception:
        return {}
    pids = {int(p) for p in i.get("pids") or []}
    names = {_exe(p).lower() for p in progs}
    ip = i.get("ip") or ""
    frozen = [f for f in g.get("frozen") or [] if int(f.get("pid", 0)) in pids or _exe(f.get("path", "")).lower() in names]
    hist = [h for h in g.get("history") or [] if i["first"] - 60 <= h.get("t", 0) <= i["last"] + 900 and
            ((ip and ip in h.get("what", "")) or any(f"pid {p}" in h.get("what", "") for p in pids)
             or any(n and n in h.get("what", "").lower() for n in names))]
    trigger = (i["kind"] in guardmode.TRIGGERS and i["level"] == "high" and not i.get("known") and not i.get("dismissed")
               and guardmode.mode_setting(ctx.cfg) == "auto")
    return {"mode": g.get("mode", "watch"), "would_act": trigger, "setting": guardmode.mode_setting(ctx.cfg),
            "frozen": frozen, "blocked": ip in (g.get("blocked") or []), "history": hist[-12:]}


def _timeline(i: dict, ev: dict, progs: list[str], ips: list[str]) -> list[dict]:
    """What else happened around the warning, involving the same address or programs."""
    lo, hi = i["first"] - NEAR, i["last"] + NEAR
    names = {_exe(p).lower() for p in progs}
    addrs = {a for a in [i.get("ip")] + ips if a}
    pids = {int(p) for p in i.get("pids") or []}
    raw = ev.get("raw") or {}
    out: list[dict] = []
    per_min: Counter = Counter()
    for d in ev.get("drops") or []:
        if lo <= d["t"] <= hi and d.get("ip") in addrs:
            per_min[(int(d["t"] // 60) * 60, d.get("ip"))] += 1
    out += [{"t": t, "source": "firewall", "what": f"{n} packet(s) from {ip} dropped"} for (t, ip), n in per_min.items()]
    for e in raw.get("logins") or []:
        t = _iso(e.get("t"))
        if lo <= t <= hi and e.get("ip") in addrs:
            out.append({"t": t, "source": "sign-in", "what": f"failed sign-in as {e.get('user', '?')} from {e.get('ip') or '?'}"})
    for d in ev.get("sigma") or []:
        if lo <= d["t"] <= hi and (_exe(str(d.get("proc", "")).split(" <- ")[0]).lower() in names or d.get("pid") in pids
                                   or any(a in d.get("details", "") for a in addrs)):
            out.append({"t": d["t"], "source": "Sigma", "what": f"{d.get('rule')} ({d.get('level')}) by {d.get('proc') or '?'}"})
    for b in raw.get("bait") or []:
        t = _iso(b.get("t"))
        if lo <= t <= hi and (i["kind"] == "bait" or _exe(str(b.get("process") or "")).lower() in names or b.get("pid") in pids):
            out.append({"t": t, "source": "bait", "what": f"{b.get('file')} opened by {b.get('process')} (pid {b.get('pid')})"})
    for h in ev.get("maltrail") or []:
        if lo <= h["t"] <= hi and (addrs & {h.get("src"), h.get("dst")} or h.get("trail") == i.get("trail")):
            out.append({"t": h["t"], "source": "Maltrail", "what": f"{h.get('type')} {h.get('trail')}: {h.get('info')}"})
    out.sort(key=lambda r: r["t"])
    return out[-120:]


# ---------------------------------------------------------------- the panel
def details(ctx: ToolContext, key: str, rdns: Callable[[str], str] = _rdns,
            signer: Callable[[list[str]], dict] = _signatures, running: Callable[[list[str]], dict] = _running) -> dict:
    """Everything about the warning with this key (defense.incident_key), or {"error": ...}."""
    from . import defense

    w = defense.watch(ctx)
    w.report(int(defense.conf(ctx.cfg).get("hours", 24)))  # cached for 20 s: the screen just built it
    ev = w.evidence or {}
    i = next((x for x in ev.get("items") or [] if x.get("key") == key), None)
    if i is None:
        return {"error": "That warning isn't in the list any more (it may have aged out). Refresh the screen."}
    rows = _rows(i, ev)
    progs, files, keys, users, ips = _gather(i, rows)
    what, todo = KIND_HELP.get(i["kind"], ("", ""))
    inc = {k: v for k, v in i.items() if k not in ("info",)}
    out = {"key": key, "title": defense.WHAT.get(i["kind"], i["kind"]), "level": i["level"], "what_it_means": what, "what_to_do": todo,
           "incident": inc, "records": rows[:MAX_ROWS], "records_total": len(rows),
           "programs": _program_facts(progs, signer, running), "files": files[:40], "registry": keys[:40],
           "accounts": users[:40], "other_addresses": [a for a in ips if a != i.get("ip")][:20],
           "guard": _guard(ctx, i, progs), "timeline": _timeline(i, ev, progs, ips), "collected_at": time.time()}
    if i.get("ip"):
        out["address"] = _address(ctx, i["ip"], i, ev, rdns)
    links = []
    for tag in {t for r in (ev.get("sigma") or []) if r.get("rule") == i.get("rule") for t in r.get("techniques") or []}:
        link = _technique_link(tag)
        if link and link not in links:
            links.append(link)
    rid = next((r.get("rule_id") for r in ev.get("sigma") or [] if r.get("rule") == i.get("rule") and r.get("rule_id")), "")
    if i["kind"] == "sigma":
        out["rule"] = {"title": i.get("rule", ""), "id": rid, "tactics": i.get("tactics") or [],
                       "file": next((r.get("rule_file") for r in ev.get("sigma") or [] if r.get("rule") == i.get("rule") and r.get("rule_file")), ""),
                       "author": next((r.get("author") for r in ev.get("sigma") or [] if r.get("rule") == i.get("rule") and r.get("author")), ""),
                       "baseline": bool(i.get("known") and not i.get("marked")), "marked_normal": bool(i.get("marked"))}
        if rid:
            links.append({"name": "The rule on GitHub (SigmaHQ)", "url": f"https://github.com/search?q={quote(rid)}&type=code"})
    if i["kind"] == "trail" and i.get("trail"):
        links.append({"name": "VirusTotal (domain or address)", "url": f"https://www.virustotal.com/gui/search/{quote(i['trail'])}"})
    out["links"] = links
    return out
