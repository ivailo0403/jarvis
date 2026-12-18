"""Defense: who is knocking on this PC, and is anything inside talking out?

Read-only. It gathers what Windows already records and turns it into incidents with the
other side's IP and what is known about it:

- Firewall log: connections the Windows firewall dropped (needs "log dropped packets" on,
  see scripts/defense/setup_defense.ps1). Many ports from one address = a port scan.
- Security log, event 4625: failed sign-ins, with the address they came from. Many from one
  address = someone guessing passwords. (Reading it needs the Event Log Readers group.)
- Microsoft Defender: threats it found and what it did with them.
- Live connections: who is connected in, what is listening for the network, and which
  programs talk out, flagged when the program runs from a temp or download folder or uses
  a port malware likes.

Addresses on the internet are looked up (country, city, ISP, network) at ipinfo.io, which is
sent the address and nothing else; local addresses never leave the PC. Answers are kept in
data/security/defense/ for a week. defense.ip_lookup: false turns the lookups off.

Nothing here ever acts against the other side. The one action is blocking an address in the
Windows firewall (block_ip), which asks you first and then needs Windows' own admin prompt.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import platform
import re
import subprocess
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable

from .registry import Registry, Risk, Tool, ToolContext, params

log = logging.getLogger(__name__)

FIREWALL_LOGS = (r"C:\ProgramData\JarvisDefense\pfirewall.log", r"C:\Windows\System32\LogFiles\Firewall\pfirewall.log")
TAIL_BYTES = 4 * 1024 * 1024  # the newest part of the firewall log is enough for a day or two
SCAN_PORTS = 10  # one address trying this many different ports...
SCAN_WINDOW = 120  # ...within this many seconds is a port scan
GUESS_TRIES = 5  # this many failed sign-ins from one address...
GUESS_WINDOW = 600  # ...within ten minutes is someone guessing passwords
CACHE_DAYS = 7
RULE_PREFIX = "JARVIS block "
# Ports that remote-control tools and old malware use; a program talking out on one of these is worth a look.
ODD_PORTS = {23, 1337, 2323, 4444, 4445, 5555, 6666, 6667, 6697, 9001, 9050, 12345, 31337}
ODD_PLACES = re.compile(r"\\(appdata\\local\\temp|temp|downloads|users\\public|\$recycle\.bin)\\", re.I)
# Home and office networks (not "private" in Python's wider sense, which also counts documentation ranges).
LOCAL_NETS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
                                                "fc00::/7", "fe80::/10")]
CGNAT = ipaddress.ip_network("100.64.0.0/10")
LEVELS = ("info", "low", "medium", "high")
WHAT = {"scan": "Port scan", "blocked": "Blocked connection", "login": "Failed sign-in", "guessing": "Password guessing",
        "threat": "Threat found by Defender", "inbound": "Connection in from outside", "outgoing": "Unusual outgoing connection"}

# One PowerShell run gathers everything Windows-side; each part fails on its own (no permission, not on).
PS_COLLECT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$since = (Get-Date).AddHours(-[int]$env:JD_HOURS)
$out = [ordered]@{ logins = @(); logins_ok = $true; threats = @(); threats_ok = $true; conns = @(); listen = @(); blocked_rules = @() }
try {
  $out.logins = @(Get-WinEvent -FilterHashtable @{LogName='Security'; Id=4625; StartTime=$since} -MaxEvents 2000 -ErrorAction Stop | ForEach-Object {
    $p = $_.Properties
    [ordered]@{ t = $_.TimeCreated.ToUniversalTime().ToString('o'); user = "$($p[5].Value)"; type = "$($p[10].Value)"; ip = "$($p[19].Value)"; port = "$($p[20].Value)"; host = "$($p[13].Value)" } })
} catch { if ($_.Exception.Message -notmatch 'No events were found') { $out.logins_ok = $false } }
try {
  $names = @{}; Get-MpThreat -ErrorAction Stop | ForEach-Object { $names["$($_.ThreatID)"] = @($_.ThreatName, "$($_.SeverityID)") }
  $out.threats = @(Get-MpThreatDetection -ErrorAction Stop | Where-Object { $_.InitialDetectionTime -ge $since } | ForEach-Object {
    $n = $names["$($_.ThreatID)"]
    [ordered]@{ t = $_.InitialDetectionTime.ToUniversalTime().ToString('o'); name = "$($n[0])"; severity = "$($n[1])"; action = "$($_.ActionSuccess)"; what = (@($_.Resources) -join '; '); process = "$($_.ProcessName)" } })
} catch { $out.threats_ok = $false }
$procs = @{}; Get-Process | ForEach-Object { $procs[$_.Id] = @($_.ProcessName, "$($_.Path)") }
$out.conns = @(Get-NetTCPConnection -State Established | ForEach-Object {
  $q = $procs[[int]$_.OwningProcess]
  [ordered]@{ local = "$($_.LocalAddress)"; lport = $_.LocalPort; remote = "$($_.RemoteAddress)"; rport = $_.RemotePort; pid = $_.OwningProcess; name = "$($q[0])"; path = "$($q[1])" } })
$out.listen = @(Get-NetTCPConnection -State Listen | ForEach-Object {
  $q = $procs[[int]$_.OwningProcess]
  [ordered]@{ local = "$($_.LocalAddress)"; lport = $_.LocalPort; pid = $_.OwningProcess; name = "$($q[0])"; path = "$($q[1])" } })
$out.blocked_rules = @(Get-NetFirewallRule -DisplayName 'JARVIS block *' | ForEach-Object { "$($_.DisplayName)" } | Sort-Object -Unique)
$out | ConvertTo-Json -Depth 5 -Compress
"""


# ---------------------------------------------------------------- settings and storage
def conf(cfg: dict) -> dict:
    return (cfg or {}).get("defense") or {}


def folder(ctx: ToolContext) -> Path:
    p = Path(ctx.data_dir) / "security" / "defense"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _save(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------- addresses
def local_kind(ip: str) -> str | None:
    """Where a non-internet address lives, or None for an internet address (or not an address)."""
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return "unknown"
    if a.is_loopback:
        return "this PC"
    if any(a in n for n in LOCAL_NETS if n.version == a.version):
        return "your local network"
    if a.version == 4 and a in CGNAT:
        return "your internet provider's network"
    if a.is_multicast or a.is_unspecified or a.is_reserved:
        return "special address"
    return None


def valid_ip(ip: str) -> str | None:
    try:
        return str(ipaddress.ip_address(str(ip).strip()))
    except ValueError:
        return None


class Lookup:
    """Country, city, ISP and network for internet addresses, from ipinfo.io, kept for a week."""

    def __init__(self, path: Path, enabled: bool = True, fetch: Callable[[str], dict] | None = None, token: str = ""):
        self.path, self.enabled, self.token = path, enabled, token
        self.fetch = fetch or self._fetch
        self.cache: dict[str, dict] = _load(path, {})
        self.lock = threading.Lock()

    def _fetch(self, ip: str) -> dict:
        import httpx

        url = f"https://ipinfo.io/{ip}/json" + (f"?token={self.token}" if self.token else "")
        r = httpx.get(url, timeout=6, headers={"Accept": "application/json"})
        r.raise_for_status()
        return r.json()

    def info(self, ip: str, budget: list[int] | None = None) -> dict:
        kind = local_kind(ip)
        if kind:
            return {"where": kind, "local": True}
        with self.lock:
            hit = self.cache.get(ip)
        if hit and time.time() - hit.get("_at", 0) < CACHE_DAYS * 86400:
            return hit
        if not self.enabled or (budget is not None and budget[0] <= 0):
            return hit or {"where": "the internet", "local": False}
        if budget is not None:
            budget[0] -= 1
        try:
            raw = self.fetch(ip)
        except Exception as e:
            log.info("ip lookup failed for %s: %s", ip, e)
            return hit or {"where": "the internet", "local": False}
        lat = lon = None
        try:
            lat, lon = (float(x) for x in str(raw.get("loc", "")).split(","))
        except ValueError:
            pass
        place = ", ".join(x for x in (raw.get("city"), raw.get("region"), raw.get("country")) if x)
        org = str(raw.get("org") or "")
        info = {"where": place or "the internet", "country": raw.get("country", ""), "city": raw.get("city", ""),
                "org": org, "asn": org.split(" ", 1)[0] if org.startswith("AS") else "", "host": raw.get("hostname", ""),
                "lat": lat, "lon": lon, "local": False, "_at": time.time()}
        with self.lock:
            self.cache[ip] = info
            try:
                _save(self.path, self.cache)
            except OSError:
                pass
        return info


# ---------------------------------------------------------------- the firewall log
def parse_firewall(text: str) -> list[dict]:
    """Dropped incoming packets from the Windows firewall log (W3C format)."""
    fields: list[str] = []
    rows = []
    for line in text.splitlines():
        if line.startswith("#Fields:"):
            fields = line[8:].split()
            continue
        if not line or line.startswith("#") or not fields:
            continue
        parts = line.split()
        if len(parts) < len(fields) - 2:
            continue
        r = dict(zip(fields, parts))
        if r.get("action") != "DROP" or r.get("path", "RECEIVE") not in ("RECEIVE", "-"):
            continue
        try:
            t = time.mktime(time.strptime(f"{r['date']} {r['time']}", "%Y-%m-%d %H:%M:%S"))
        except (KeyError, ValueError):
            continue
        rows.append({"t": t, "proto": r.get("protocol", ""), "ip": r.get("src-ip", ""), "port": r.get("dst-port", "-"),
                     "dst": r.get("dst-ip", "")})
    return rows


def read_firewall(cfg: dict) -> tuple[str, str]:
    """(text, path) of the newest part of the firewall log; ("", reason) when it can't be read."""
    paths = [conf(cfg).get("firewall_log")] if conf(cfg).get("firewall_log") else list(FIREWALL_LOGS)
    why = "the firewall log isn't on (run scripts/defense/setup_defense.ps1 as administrator)"
    for p in paths:
        path = Path(p)
        try:
            size = path.stat().st_size
            with path.open("rb") as f:
                f.seek(max(0, size - TAIL_BYTES))
                head = b""
                if size > TAIL_BYTES:  # keep the field names, which only the top of the file has
                    with path.open("rb") as top:
                        head = b"".join(ln for ln in top.readlines(4096) if ln.startswith(b"#"))
                return (head + f.read()).decode("utf-8", "replace"), str(path)
        except PermissionError:
            why = f"no permission to read {path} (run scripts/defense/setup_defense.ps1 as administrator)"
        except OSError:
            continue
    return "", why


def _iso(t: str) -> float:
    try:
        from datetime import datetime

        return datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return 0.0


# ---------------------------------------------------------------- turning records into incidents
def incidents(drops: list[dict], logins: list[dict], threats: list[dict], conns: list[dict], listen: list[dict],
              since: float) -> list[dict]:
    """Group raw records into incidents: one per address and kind, newest first."""
    out: list[dict] = []
    by_ip: dict[str, list[dict]] = defaultdict(list)
    for d in drops:
        if d["t"] >= since and valid_ip(d["ip"]):
            by_ip[d["ip"]].append(d)
    for ip, rows in by_ip.items():
        rows.sort(key=lambda r: r["t"])
        ports = sorted({r["port"] for r in rows if r["port"] not in ("-", "")}, key=lambda p: int(p) if p.isdigit() else 0)
        scan = False
        for i, r in enumerate(rows):  # many different ports inside one short window
            window = {x["port"] for x in rows[i:] if x["t"] - r["t"] <= SCAN_WINDOW}
            if len(window) >= SCAN_PORTS:
                scan = True
                break
        out.append({"kind": "scan" if scan else "blocked", "level": "medium" if scan else "low", "ip": ip,
                    "count": len(rows), "first": rows[0]["t"], "last": rows[-1]["t"], "ports": ports[:40],
                    "detail": f"{len(ports)} port(s) tried, {len(rows)} packet(s) dropped by the firewall"})
    fails: dict[str, list[dict]] = defaultdict(list)
    for e in logins:
        t = _iso(e.get("t", ""))
        if t >= since:
            fails[e.get("ip") or "-"].append({**e, "t": t})
    for ip, rows in fails.items():
        rows.sort(key=lambda r: r["t"])
        guessing = any(sum(1 for x in rows[i:] if x["t"] - r["t"] <= GUESS_WINDOW) >= GUESS_TRIES for i, r in enumerate(rows))
        users = sorted({r.get("user", "") for r in rows if r.get("user")})
        how = {"2": "at the keyboard", "3": "over the network", "10": "by Remote Desktop", "7": "unlocking the screen"}
        ways = sorted({how.get(str(r.get("type")), "type " + str(r.get("type"))) for r in rows})
        out.append({"kind": "guessing" if guessing else "login", "level": "high" if guessing else ("medium" if valid_ip(ip) and not local_kind(ip) else "low"),
                    "ip": ip if valid_ip(ip) else "", "count": len(rows), "first": rows[0]["t"], "last": rows[-1]["t"],
                    "ports": [], "detail": f"{len(rows)} failed sign-in(s) as {', '.join(users[:5]) or '?'} ({', '.join(ways)})"})
    for th in threats:
        t = _iso(th.get("t", ""))
        if t >= since:
            sev = {"5": "high", "4": "high", "2": "medium", "1": "low"}.get(str(th.get("severity")), "high")
            out.append({"kind": "threat", "level": sev, "ip": "", "count": 1, "first": t, "last": t, "ports": [],
                        "detail": f"{th.get('name') or 'Unknown threat'} in {th.get('what') or th.get('process') or '?'}"
                                  f" ({'removed or blocked' if str(th.get('action')).lower() == 'true' else 'action may have failed'})"})
    listening = {int(x["lport"]) for x in listen if not str(x.get("local", "")).startswith(("127.", "::1"))}
    now = time.time()
    for c in conns:
        ip = str(c.get("remote", ""))
        if local_kind(ip) in ("this PC", "special address"):
            continue
        inbound = int(c.get("lport") or 0) in listening
        path, rport = str(c.get("path") or ""), int(c.get("rport") or 0)
        flags = []
        if ODD_PLACES.search(path + "\\"):
            flags.append("program runs from a temp or download folder")
        if not inbound and rport in ODD_PORTS:
            flags.append(f"uses port {rport}, a favourite of remote-control tools")
        if inbound and not local_kind(ip):
            out.append({"kind": "inbound", "level": "medium", "ip": ip, "count": 1, "first": now, "last": now,
                        "ports": [str(c.get("lport"))], "detail": f"{c.get('name') or '?'} accepted a connection on port {c.get('lport')}"})
        elif flags and not local_kind(ip):
            out.append({"kind": "outgoing", "level": "medium", "ip": ip, "count": 1, "first": now, "last": now,
                        "ports": [str(rport)], "detail": f"{c.get('name') or '?'} ({path or 'no path'}): {'; '.join(flags)}"})
    out.sort(key=lambda i: (i["last"]), reverse=True)
    return out


def overall(items: list[dict]) -> str:
    top = max((LEVELS.index(i["level"]) for i in items), default=0)
    return LEVELS[top]


def exposed(listen: list[dict]) -> list[dict]:
    """Programs listening for the network, not just for this PC."""
    seen, out = set(), []
    for x in listen:
        local = str(x.get("local", ""))
        if local.startswith(("127.", "::1")):
            continue
        key = (int(x.get("lport") or 0), x.get("name"))
        if key in seen:
            continue
        seen.add(key)
        out.append({"port": key[0], "name": x.get("name") or "?", "path": x.get("path") or "", "on": local})
    return sorted(out, key=lambda x: x["port"])


def hourly(items: list[dict], drops: list[dict], hours: int, now: float) -> list[dict]:
    """Counts per hour for the chart: blocked packets, failed sign-ins, threats."""
    start = now - hours * 3600
    buckets = [{"t": start + i * 3600, "blocked": 0, "login": 0, "threat": 0} for i in range(hours)]

    def put(t: float, key: str, n: int = 1) -> None:
        i = int((t - start) // 3600)
        if 0 <= i < hours:
            buckets[i][key] += n

    for d in drops:
        put(d["t"], "blocked")
    for i in items:
        if i["kind"] in ("login", "guessing"):
            put(i["last"], "login", i["count"])
        elif i["kind"] == "threat":
            put(i["last"], "threat")
    return buckets


# ---------------------------------------------------------------- gathering
class Watch:
    """Collects and caches; the dashboard screen, the tool and the alert loop all read from here."""

    def __init__(self, ctx: ToolContext, runner: Callable[[int], dict] | None = None,
                 firewall: Callable[[dict], tuple[str, str]] | None = None, lookup: Lookup | None = None):
        self.ctx = ctx
        self.runner = runner or self._powershell
        self.firewall = firewall or read_firewall
        c = conf(ctx.cfg)
        self.lookup = lookup or Lookup(folder(ctx) / "ipinfo.json", bool(c.get("ip_lookup", True)), token=str(c.get("ipinfo_token") or ""))
        self.cached: tuple[float, int, dict] | None = None
        self.lock = threading.Lock()

    @staticmethod
    def _powershell(hours: int) -> dict:
        if platform.system() != "Windows":
            return {"unsupported": True}
        import os

        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS_COLLECT], capture_output=True,
                           text=True, timeout=60, env={**os.environ, "JD_HOURS": str(hours)},
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            return json.loads(r.stdout.strip() or "{}")
        except ValueError:
            return {"error": (r.stderr or r.stdout)[:300]}

    def report(self, hours: int = 24, fresh: bool = False) -> dict:
        with self.lock:
            if not fresh and self.cached and self.cached[1] == hours and time.time() - self.cached[0] < 20:
                return self.cached[2]
            data = self._build(hours)
            self.cached = (time.time(), hours, data)
            return data

    def _build(self, hours: int) -> dict:
        now = time.time()
        since = now - hours * 3600
        raw = self.runner(hours) or {}
        text, fw = self.firewall(self.ctx.cfg)
        drops = parse_firewall(text) if text else []
        items = incidents(drops, raw.get("logins") or [], raw.get("threats") or [], raw.get("conns") or [],
                          raw.get("listen") or [], since)
        budget = [int(conf(self.ctx.cfg).get("lookups_per_refresh", 25))]
        for i in items:
            if i["ip"]:
                i["info"] = self.lookup.info(i["ip"], budget)
        blocked = {r[len(RULE_PREFIX):].split(" ")[0] for r in raw.get("blocked_rules") or []}
        for i in items:
            i["blocked"] = i["ip"] in blocked
        outgoing = Counter()
        for c in raw.get("conns") or []:
            ip = str(c.get("remote", ""))
            if not local_kind(ip):
                outgoing[(c.get("name") or "?", ip)] += 1
        talkers = []
        for (name, ip), n in outgoing.most_common(15):
            talkers.append({"name": name, "ip": ip, "count": n, "info": self.lookup.info(ip, budget)})
        sources = {
            "firewall": {"ok": bool(text), "note": fw},
            "logins": {"ok": bool(raw.get("logins_ok", not raw.get("unsupported"))) and not raw.get("unsupported"),
                       "note": "" if raw.get("logins_ok", True) else "no permission to read the Security log (Event Log Readers)"},
            "defender": {"ok": bool(raw.get("threats_ok", not raw.get("unsupported"))) and not raw.get("unsupported"), "note": ""},
            "connections": {"ok": not raw.get("unsupported") and "conns" in raw, "note": ""},
        }
        if raw.get("unsupported"):
            for s in sources.values():
                s["note"] = s["note"] or "Windows only"
        counts = Counter(i["kind"] for i in items)
        return {"level": overall(items), "hours": hours, "at": now, "incidents": items[:300],
                "counts": {"blocked": sum(1 for d in drops if d["t"] >= since), "scans": counts["scan"],
                           "logins": sum(i["count"] for i in items if i["kind"] in ("login", "guessing")),
                           "guessing": counts["guessing"], "threats": counts["threat"],
                           "outgoing": counts["outgoing"], "inbound": counts["inbound"]},
                "attackers": len({i["ip"] for i in items if i["ip"] and i["kind"] != "outgoing"}),
                "hourly": hourly(items, [d for d in drops if d["t"] >= since], hours, now),
                "exposed": exposed(raw.get("listen") or []), "talkers": talkers, "blocked_ips": sorted(blocked),
                "sources": sources, "error": raw.get("error", ""), "setup": "scripts/defense/setup_defense.ps1",
                "lookups": bool(conf(self.ctx.cfg).get("ip_lookup", True))}


_WATCH: dict[int, Watch] = {}


def watch(ctx: ToolContext) -> Watch:
    w = _WATCH.get(id(ctx))
    if w is None:
        w = _WATCH[id(ctx)] = Watch(ctx)
    return w


# ---------------------------------------------------------------- the screen, the tools, the alerts
def status(ctx: ToolContext) -> dict:
    return watch(ctx).report(int(conf(ctx.cfg).get("hours", 24)))


def _when(t: float) -> str:
    return time.strftime("%d %b %H:%M", time.localtime(t))


def describe(i: dict) -> str:
    info = i.get("info") or {}
    who = i["ip"] or "this PC"
    if i["ip"]:
        bits = [info.get("where", "")] + ([info["org"]] if info.get("org") else []) + ([info["host"]] if info.get("host") else [])
        who += " (" + ", ".join(b for b in bits if b) + ")"
    return f"[{i['level'].upper()}] {WHAT.get(i['kind'], i['kind'])} from {who}: {i['detail']}; last {_when(i['last'])}"


def intrusion_report(ctx: ToolContext, hours: int = 24) -> str:
    hours = max(1, min(int(hours or 24), 24 * 14))
    d = watch(ctx).report(hours, fresh=True)
    off = [k for k, s in d["sources"].items() if not s["ok"]]
    head = {"info": "All quiet", "low": "Nothing serious", "medium": "Worth a look", "high": "Act now"}[d["level"]]
    c = d["counts"]
    lines = [f"{head}. Last {hours} h: {c['blocked']} blocked packet(s), {c['scans']} port scan(s), {c['logins']} failed sign-in(s), "
             f"{c['threats']} threat(s), {c['outgoing']} unusual outgoing connection(s), from {d['attackers']} address(es)."]
    serious = [i for i in d["incidents"] if i["level"] in ("medium", "high")]
    lines += [describe(i) for i in (serious or d["incidents"])[:12]]
    if d["exposed"]:
        lines.append("Listening for the network: " + ", ".join(f"{x['port']} ({x['name']})" for x in d["exposed"][:12]))
    if off:
        lines.append("Not visible yet: " + "; ".join(f"{k} ({d['sources'][k]['note'] or 'off'})" for k in off))
    lines.append("The other side's addresses are information only; JARVIS never acts against them. block_ip blocks one in the firewall.")
    return "\n".join(lines)


def _block_command(ip: str, on: bool) -> str:
    name = f"{RULE_PREFIX}{ip}"
    if not on:
        return f"Remove-NetFirewallRule -DisplayName '{name} in','{name} out'"
    return (f"New-NetFirewallRule -DisplayName '{name} in' -Direction Inbound -Action Block -RemoteAddress {ip} | Out-Null; "
            f"New-NetFirewallRule -DisplayName '{name} out' -Direction Outbound -Action Block -RemoteAddress {ip} | Out-Null")


def _elevated(command: str) -> tuple[bool, str]:
    """Run one PowerShell command as administrator: Windows shows its own admin prompt."""
    if platform.system() != "Windows":
        return False, "blocking addresses works on Windows only"
    arg = command.replace("'", "''")
    outer = (f"$p = Start-Process powershell -Verb RunAs -Wait -PassThru -WindowStyle Hidden "
             f"-ArgumentList '-NoProfile','-Command','{arg}'; exit $p.ExitCode")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", outer], capture_output=True, text=True, timeout=120,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return False, "Windows' admin prompt wasn't answered in time"
    if r.returncode != 0:
        return False, (r.stderr.strip().splitlines() or ["the admin prompt was refused"])[-1][:200]
    return True, ""


def block_ip(ctx: ToolContext, ip: str, unblock: bool = False) -> str:
    addr = valid_ip(ip)
    if not addr:
        return f"ERROR: '{ip}' isn't an IP address."
    if local_kind(addr) in ("this PC", "special address"):
        return f"ERROR: {addr} is {local_kind(addr)}; blocking it would break this PC, so I won't."
    ok, why = _elevated(_block_command(addr, not unblock))
    if not ok:
        return f"ERROR: {why}."
    watch(ctx).cached = None
    if unblock:
        return f"Unblocked {addr}: the firewall rules 'JARVIS block {addr}' are gone."
    return (f"Blocked {addr} in the Windows firewall, both ways (rules 'JARVIS block {addr} in/out'). "
            "Undo it from the Defense screen or with block_ip unblock=true.")


class Alerts:
    """Checks every minute while the dashboard runs; tells you about new medium and high incidents once."""

    def __init__(self, ctx: ToolContext, tell: Callable[[str], None], every: float = 60.0):
        self.ctx, self.tell, self.every = ctx, tell, every
        self.path = folder(ctx) / "alerted.json"
        self.stop = threading.Event()

    def key(self, i: dict) -> str:
        return f"{i['kind']}|{i['ip']}|{i['detail'][:60] if i['kind'] in ('threat', 'outgoing') else ''}"

    def check(self) -> list[str]:
        c = conf(self.ctx.cfg)
        floor = LEVELS.index(str(c.get("alert", "medium")) if c.get("alert", "medium") in LEVELS else "medium")
        d = watch(self.ctx).report(int(c.get("hours", 24)), fresh=True)
        seen: dict[str, float] = _load(self.path, {})
        now = time.time()
        new = [i for i in d["incidents"] if LEVELS.index(i["level"]) >= floor and not i.get("blocked")
               and now - seen.get(self.key(i), 0) > 6 * 3600]
        for i in new:
            seen[self.key(i)] = now
        if new:
            _save(self.path, {k: v for k, v in seen.items() if now - v < 7 * 86400})
            text = "Defense alert:\n" + "\n".join(describe(i) for i in new[:6])
            if len(new) > 6:
                text += f"\n…and {len(new) - 6} more. Open Apps > Defense."
            self.tell(text)
        return [describe(i) for i in new]

    def loop(self) -> None:
        while not self.stop.wait(self.every):
            try:
                self.check()
            except Exception as e:
                log.info("defense check failed: %s", e)

    def start(self) -> "Alerts":
        threading.Thread(target=self.loop, name="defense-alerts", daemon=True).start()
        return self


def register(reg: Registry) -> None:
    reg.add(Tool("intrusion_report", "Is anyone targeting this PC? Port scans and connections the firewall blocked, failed "
                 "sign-ins, threats Defender found, and unusual connections in or out, each with the other side's IP, "
                 "country, ISP and hostname. Read-only.",
                 params([], hours={"type": "integer", "description": "how far back to look (default 24)"}), intrusion_report))
    reg.add(Tool("block_ip", "Block one IP address in the Windows firewall (in and out), or unblock it. Windows shows its "
                 "admin prompt. Use only on an address from intrusion_report that the user wants blocked.",
                 params(["ip"], ip={"type": "string"}, unblock={"type": "boolean"}), block_ip, risk=Risk.CONFIRM,
                 never_auto=True,
                 describe=lambda a: f"{'Unblock' if a.get('unblock') else 'Block'} {a.get('ip', '')} in the Windows firewall"))
