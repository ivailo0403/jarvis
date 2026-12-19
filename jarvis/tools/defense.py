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

Deep watch (scripts/defense/setup_deep_defense.ps1) adds what catches a careful intruder: Sysmon,
Hayabusa running the Sigma rules over the newest events every few minutes (Hunt), bait files whose
every read is audited, alarms for erased logs and protection switched off, and a copy of every alert
off this PC (Telegram, and a cloud-synced folder).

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

FIREWALL_LOGS = (r"C:\ProgramData\JarvisDefense\pfirewall.log", r"C:\ProgramData\JarvisDefense\readable\pfirewall.log",
                 r"C:\Windows\System32\LogFiles\Firewall\pfirewall.log")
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
FRESH_PID = 600  # Windows reuses process ids: an id from an older event may belong to another program by now
WHAT = {"scan": "Port scan", "blocked": "Blocked connection", "login": "Failed sign-in", "guessing": "Password guessing",
        "threat": "Threat found by Defender", "inbound": "Connection in from outside", "outgoing": "Unusual outgoing connection",
        "sigma": "Attacker behaviour (Sigma rule)", "wiped": "Logs erased", "tamper": "Protection switched off",
        "bait": "Bait file opened", "trail": "Known-bad address or domain (Maltrail)", "ids": "Network attack (Suricata)"}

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
# Signs a careful intruder leaves: logs wiped, Sysmon or Defender switched off, a bait file opened.
$out.wiped = @(Get-WinEvent -FilterHashtable @{LogName='Security'; Id=1102; StartTime=$since} -MaxEvents 20 | ForEach-Object { [ordered]@{ t = $_.TimeCreated.ToUniversalTime().ToString('o'); log = 'Security' } }) +
             @(Get-WinEvent -FilterHashtable @{LogName='System'; Id=104; StartTime=$since} -MaxEvents 20 | ForEach-Object { [ordered]@{ t = $_.TimeCreated.ToUniversalTime().ToString('o'); log = "$($_.Properties[2].Value)" } })
$svc = Get-Service Sysmon64, Sysmon -ErrorAction SilentlyContinue | Select-Object -First 1
$out.sysmon = if ($svc) { "$($svc.Status)" } else { 'missing' }
$mp = Get-MpComputerStatus
$out.defender = if ($mp) { [ordered]@{ realtime = [bool]$mp.RealTimeProtectionEnabled; tamper = [bool]$mp.IsTamperProtected; antivirus = [bool]$mp.AntivirusEnabled } } else { $null }
$bait = @($env:JD_BAIT -split '\|' | Where-Object { $_ })
if ($bait.Count) {
  $out.bait = @(Get-WinEvent -FilterHashtable @{LogName='Security'; Id=4663; StartTime=$since} -MaxEvents 3000 | Where-Object { $bait -contains "$($_.Properties[6].Value)" } | ForEach-Object {
    $p = $_.Properties
    [ordered]@{ t = $_.TimeCreated.ToUniversalTime().ToString('o'); file = "$($p[6].Value)"; user = "$($p[1].Value)"; pid = [int64]$p[10].Value; process = "$($p[11].Value)" } })
}
$out | ConvertTo-Json -Depth 5 -Compress
"""


# ---------------------------------------------------------------- settings and storage
def conf(cfg: dict) -> dict:
    return (cfg or {}).get("defense") or {}


DEFENSE_DIR = Path(r"C:\ProgramData\JarvisDefense")
# Bait files the setup script makes; nobody has a reason to open them, so any read is a strong sign.
BAIT_DEFAULT = ("~/Documents/Passwords.kdbx", "~/Desktop/bank-logins.txt", "~/Documents/crypto-wallet-backup.txt")
# Programs that read every file as part of their job (antivirus, search, cloud sync): their reads aren't alarms.
BAIT_READERS = {"msmpeng.exe", "mpdefendercoreservice.exe", "searchprotocolhost.exe", "searchindexer.exe",
                "searchfilterhost.exe", "onedrive.exe", "filecoauth.exe"}


def bait_files(cfg: dict) -> list[str]:
    items = conf(cfg).get("bait_files")
    if items is None:  # the setup script writes where it really put them (Documents may live in OneDrive)
        try:
            items = [ln.strip() for ln in (DEFENSE_DIR / "bait.txt").read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
        except OSError:
            items = list(BAIT_DEFAULT)
    return [str(Path(p).expanduser()) for p in items or []]


def hayabusa_exe(cfg: dict) -> Path | None:
    given = conf(cfg).get("hayabusa")
    if given:
        return Path(given) if Path(given).is_file() else None
    found = sorted((DEFENSE_DIR / "hayabusa").glob("hayabusa*.exe")) if (DEFENSE_DIR / "hayabusa").is_dir() else []
    return next((f for f in found if "live-response" not in f.name.lower()), None)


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
    why = ""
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
            # the first refusal is the one to fix (the JarvisDefense log, not Windows' own folder)
            why = why or (f"no permission to read {path}. Run scripts/defense/setup_defense.ps1 as administrator "
                          "again: it adds a task that keeps the log readable")
        except OSError:
            continue
    return "", why or "the firewall log isn't on (run scripts/defense/setup_defense.ps1 as administrator)"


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


def tamper_incidents(raw: dict, since: float) -> list[dict]:
    """A careful intruder's traces: wiped logs, Sysmon or Defender off, a bait file opened."""
    out, now = [], time.time()
    for w in raw.get("wiped") or []:
        t = _iso(w.get("t", ""))
        if t >= since:
            out.append({"kind": "wiped", "level": "high", "ip": "", "count": 1, "first": t, "last": t, "ports": [],
                        "detail": f"the {w.get('log') or '?'} log was erased; intruders do this to hide what they did"})
    if raw.get("sysmon") not in (None, "missing", "Running"):
        out.append({"kind": "tamper", "level": "high", "ip": "", "count": 1, "first": now, "last": now, "ports": [],
                    "detail": f"Sysmon is {raw['sysmon']}: it records everything that runs, and it was switched off"})
    mp = raw.get("defender") or {}
    if mp and (mp.get("realtime") is False or mp.get("antivirus") is False):
        out.append({"kind": "tamper", "level": "high", "ip": "", "count": 1, "first": now, "last": now, "ports": [],
                    "detail": "Microsoft Defender's real-time protection is off"})
    me = __import__("os").getpid()
    reads: dict[str, list[dict]] = defaultdict(list)
    for b in raw.get("bait") or []:
        proc = str(b.get("process") or "")
        if Path(proc.replace("\\", "/")).name.lower() in BAIT_READERS or int(b.get("pid") or 0) == me:
            continue
        t = _iso(b.get("t", ""))
        if t >= since:
            reads[str(b.get("file"))].append({**b, "t": t})
    for f, rows in reads.items():
        rows.sort(key=lambda r: r["t"])
        procs = sorted({Path(str(r.get("process") or "?").replace("\\", "/")).name for r in rows})
        out.append({"kind": "bait", "level": "high", "ip": "", "count": len(rows), "first": rows[0]["t"], "last": rows[-1]["t"],
                    "ports": [], "pids": sorted({int(r.get("pid") or 0) for r in rows if r["t"] > now - FRESH_PID} - {0}),
                    "pidpaths": sorted({(int(r.get("pid") or 0), str(r.get("process") or "")) for r in rows if r["t"] > now - FRESH_PID and r.get("pid")}),
                    "procs": sorted({str(r.get("process") or "") for r in rows} - {""}), "detail": f"bait file {f} was opened by {', '.join(procs)} as {rows[-1].get('user') or '?'}"})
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


# ---------------------------------------------------------------- hunting with Sigma rules (Hayabusa)
# Logs worth hunting in. Missing ones (Sysmon not installed yet) are skipped.
HUNT_CHANNELS = ("Security", "System", "Microsoft-Windows-Sysmon/Operational", "Microsoft-Windows-PowerShell/Operational",
                 "Windows PowerShell", "Microsoft-Windows-Windows Defender/Operational", "Microsoft-Windows-TaskScheduler/Operational",
                 "Microsoft-Windows-WMI-Activity/Operational", "Microsoft-Windows-Bits-Client/Operational",
                 "Microsoft-Windows-TerminalServices-LocalSessionManager/Operational", "Microsoft-Windows-Windows Firewall With Advanced Security/Firewall")
HUNT_LEVEL = {"crit": "high", "critical": "high", "high": "high", "med": "medium", "medium": "medium", "low": "low"}
HUNT_KEEP_DAYS = 7
HUNT_PARSER = 3  # bump when parse_hayabusa learns something: the next hunt re-reads the last day with it
# Hayabusa's generic "(Sysmon Alert)" rules fire on every Sysmon event that sysmon-modular tags: hundreds a day
# on a normal PC (measured: ~1,100 of ~1,700 medium/high hits in one day). The specific Sigma rules stay.
HUNT_IGNORE_DEFAULT = ("(Sysmon Alert)",)
HUNT_FIELDS_PER_RULE = 5  # hits per rule that keep every event field for the Info panel


PROC_KEYS = ("Proc", "Image", "SrcProc", "Path", "TgtProc")
# Windows' own shells and launchers: every attacker uses them too, so "this rule is fine from cmd.exe" would blind the
# rule. For these the mark also names the program that started them ("cmd.exe <- claude.exe").
GENERIC = {"cmd.exe", "powershell.exe", "pwsh.exe", "rundll32.exe", "regsvr32.exe", "mshta.exe", "wscript.exe", "cscript.exe",
           "conhost.exe", "wsl.exe", "bash.exe", "python.exe", "pythonw.exe", "node.exe", "svchost.exe", "dllhost.exe",
           "msiexec.exe", "wmic.exe", "schtasks.exe", "sc.exe", "reg.exe", "certutil.exe", "bitsadmin.exe", "explorer.exe"}


def _first_word(cmd: str) -> str:
    m = re.match(r'\s*"([^"]+)"|\s*(\S+)', cmd or "")
    return (m.group(1) or m.group(2)) if m else ""


def _program(details, extra=None) -> str:
    """The program a Sigma hit is about: its Proc/Image field, else the first word of its command line. For Windows'
    own shells and launchers, also the program that started it; with no parent known, nothing (so it can't be marked)."""
    if not isinstance(details, dict):
        return ""
    proc = next((str(details[k]).strip() for k in PROC_KEYS if details.get(k) not in (None, "", "-")), "")
    proc = proc or _first_word(str(details.get("Cmdline") or details.get("CommandLine") or ""))
    if Path(proc.replace("\\", "/")).name.lower() not in GENERIC:
        return proc
    extra = extra if isinstance(extra, dict) else {}
    parent = next((str(src[k]).strip() for src in (details, extra) for k in ("ParentImage", "ParentProc", "ParentProcessName")
                   if src.get(k) not in (None, "", "-")), "")
    parent = parent or next((_first_word(str(src[k])) for src in (details, extra) for k in ("ParentCmdline", "ParentCommandLine")
                             if src.get(k) not in (None, "", "-")), "")
    return f"{proc} <- {parent}" if parent else ""


def markable(program: str) -> bool:
    """A shell or launcher on its own is too broad to mark normal; with the program that started it, it's fine."""
    return bool(program) and ("<-" in program or Path(program.replace("\\", "/")).name.lower() not in GENERIC)


def parse_hayabusa(lines: list[str], ignore: tuple[str, ...] | list[str] = ()) -> list[dict]:
    """Hayabusa's JSONL output (dfir-timeline -t jsonl; json-timeline -L before 4.5) as detections: rule, level, when, details, ATT&CK tactics."""
    out = []
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        level = HUNT_LEVEL.get(str(r.get("Level", "")).lower())
        if not level:
            continue  # informational
        if any(x and x.lower() in str(r.get("RuleTitle", "")).lower() for x in ignore):
            continue
        details = r.get("Details")
        proc = _program(details, r.get("ExtraFieldInfo"))
        try:
            raw_pid = str((details if isinstance(details, dict) else {}).get("PID") or 0).strip()
            pid = int(raw_pid, 16) if raw_pid.lower().startswith("0x") else int(raw_pid)  # Security 4688 writes hex
        except (TypeError, ValueError):
            pid = 0
        fields = _fields(details)
        extra = _fields(r.get("ExtraFieldInfo"))
        if isinstance(details, dict):
            details = " ¦ ".join(f"{k}: {v}" for k, v in details.items() if v not in ("", "-", None))
        tactics = r.get("MitreTactics") or []
        if isinstance(tactics, str):
            tactics = [t.strip() for t in tactics.split("¦") if t.strip()]
        stamp = re.sub(r"^(\S+) (\S+) ?", r"\1T\2", str(r.get("Timestamp", "")).strip())  # "2026-12-18 10:00:00.000 +00:00"
        out.append({"t": _iso(stamp), "rule": str(r.get("RuleTitle", "?")), "level": level,
                    "channel": str(r.get("Channel", "")), "event": r.get("EventID", ""), "record": r.get("RecordID", ""),
                    "details": str(details or "")[:400], "tactics": list(tactics)[:4], "rule_id": str(r.get("RuleID", "")),
                    "proc": proc, "pid": pid, "fields": fields, "extra": extra, "computer": str(r.get("Computer", ""))[:80],
                    "techniques": [str(x) for x in (r.get("MitreTags") or [])][:8] if isinstance(r.get("MitreTags"), list)
                    else [t.strip() for t in str(r.get("MitreTags") or "").split("¦") if t.strip()][:8],
                    "rule_file": str(r.get("RuleFile", ""))[:120], "author": str(r.get("RuleAuthor", ""))[:120]})
    return out


def _fields(d, keys: int = 40, chars: int = 600, total: int = 3000) -> dict:
    """An event's fields for the Info panel, trimmed so a week of detections stays small."""
    if not isinstance(d, dict):
        return {}
    out, used = {}, 0
    for k, v in list(d.items())[:keys]:
        if v in ("", "-", None) or used >= total:
            continue
        v = str(v)[:min(chars, total - used)]
        out[str(k)[:60]] = v
        used += len(v)
    return out


class Hunt:
    """Every few minutes: copy the newest events out of the logs (wevtutil, no admin needed with Event Log
    Readers), let Hayabusa run thousands of Sigma rules over them, keep a week of detections."""

    def __init__(self, ctx: ToolContext, runner: Callable[..., subprocess.CompletedProcess] | None = None):
        self.ctx = ctx
        self.dir = folder(ctx) / "hunt"
        self.path = folder(ctx) / "detections.json"
        self.runner = runner or (lambda argv, cwd=None: subprocess.run(argv, capture_output=True, text=True, timeout=600, cwd=cwd,
                                                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)))
        self.lock = threading.Lock()

    def state(self) -> dict:
        return _load(self.path, {"last": 0, "items": [], "ran": 0, "note": ""})

    def detections(self, since: float) -> list[dict]:
        return [d for d in self.state()["items"] if d["t"] >= since]

    def run(self, now: float | None = None) -> dict:
        with self.lock:
            now = now or time.time()
            st = self.state()
            exe = hayabusa_exe(self.ctx.cfg)
            if not exe:
                st["note"] = "Hayabusa isn't installed (run scripts/defense/setup_deep_defense.ps1 as administrator)"
                _save(self.path, st)
                return st
            reparse = st.get("parser", 1) < HUNT_PARSER
            start = now - 24 * 3600 if reparse else max(st.get("last", 0) - 60, now - 24 * 3600)  # a minute of overlap; never more than a day
            ms = int((now - start) * 1000)
            self.dir.mkdir(parents=True, exist_ok=True)
            for old in self.dir.glob("*.evtx"):
                old.unlink(missing_ok=True)
            got = 0
            for i, ch in enumerate(HUNT_CHANNELS):
                r = self.runner(["wevtutil", "epl", ch, str(self.dir / f"{i:02d}.evtx"), f"/q:*[System[TimeCreated[timediff(@SystemTime) <= {ms}]]]", "/ow:true"])
                got += r.returncode == 0
            out = self.dir / "detections.jsonl"
            c = conf(self.ctx.cfg)
            min_level = str(c.get("hunt_min_level") or "medium").lower()
            min_level = min_level if min_level in ("low", "medium", "high", "critical") else "medium"
            ignore = c.get("hunt_ignore", HUNT_IGNORE_DEFAULT)
            ignore = [str(x) for x in (ignore if isinstance(ignore, (list, tuple)) else [ignore]) if x]
            common = ["--directory", str(self.dir), "--output", str(out), "--no-wizard", "--quiet", "--no-summary",
                      "--clobber", "--min-level", min_level, "--profile", "verbose"]
            # Hayabusa 4.5+ has one dfir-timeline command (-t picks the format, --utc is lower case);
            # older ones had json-timeline with --JSONL-output and --UTC.
            styles = {"dfir": ["dfir-timeline", *common, "--utc", "-t", "jsonl"],
                      "json": ["json-timeline", *common, "--UTC", "--JSONL-output"]}
            order = [st.get("hb_style", "dfir")] + [k for k in styles if k != st.get("hb_style", "dfir")]
            for style in order:
                out.unlink(missing_ok=True)
                r = self.runner([str(exe), *styles[style]], str(exe.parent))  # its rules folder is found from where it runs
                said = (r.stderr or "") + (r.stdout or "")
                if not (r.returncode != 0 and re.search(r"unrecognized subcommand|unexpected argument|invalid value", said)):
                    st["hb_style"] = style
                    break
            if r.returncode != 0 and not out.exists():
                st["note"] = f"Hayabusa failed: {(r.stderr or r.stdout or '').strip()[-200:]}"
                _save(self.path, st)
                return st
            try:
                found = parse_hayabusa(out.read_text(encoding="utf-8", errors="replace").splitlines(), ignore)
            except OSError:
                found = []
            if not st.get("baseline_at"):
                # The first hunt looks back a day, over this PC's normal life and the setup itself. Rules that fire
                # then are its baseline: still listed, but not pushed as alerts. A rule seen for the first time later
                # alerts at its own level.
                st["baseline"] = sorted({d["rule"] for d in found})
                st["baseline_at"] = now
            if reparse:  # the day just re-read replaces what an older parser kept of it
                st["items"] = [d for d in st["items"] if d["t"] < start]
                st["parser"] = HUNT_PARSER
            seen = {(d["rule"], d["channel"], str(d["record"])) for d in st["items"]}
            new = [d for d in found if (d["rule"], d["channel"], str(d["record"])) not in seen]
            keep = now - HUNT_KEEP_DAYS * 86400
            st["items"] = sorted([d for d in st["items"] + new if d["t"] >= keep], key=lambda d: d["t"], reverse=True)[:2000]
            per_rule: Counter = Counter()
            for d in st["items"]:  # every field of the newest few hits of each rule; older ones keep the summary
                per_rule[d["rule"]] += 1
                if per_rule[d["rule"]] > HUNT_FIELDS_PER_RULE:
                    d.pop("fields", None)
                    d.pop("extra", None)
            st.update({"last": now, "ran": now, "logs": got, "note": "" if got else "no logs could be read (Event Log Readers?)",
                       "new": len(new)})
            _save(self.path, st)
            return st


def sigma_incidents(dets: list[dict], baseline: set[str] | list[str] = (), normal: set[tuple[str, str]] | None = None) -> list[dict]:
    """One incident per rule: how often it fired, when last, and the newest details. Rules in the baseline (they
    already fired on this PC's normal activity before the first hunt) count as low, so they don't alert. So do hits
    of a rule by a program the user marked as normal (rule and program together: the same rule from any other
    program still alerts)."""
    baseline, normal = set(baseline), normal or set()
    by_rule: dict[tuple[str, bool], list[dict]] = defaultdict(list)
    for d in dets:
        by_rule[(d["rule"], (d["rule"], d.get("proc", "").lower()) in normal)].append(d)
    out = []
    for (rule, marked), rows in by_rule.items():
        rows.sort(key=lambda d: d["t"])
        top = max(rows, key=lambda d: LEVELS.index(d["level"]))
        tactics = sorted({t for d in rows for t in d.get("tactics", [])})
        known = rule in baseline or marked
        why = " (marked normal by you for this program, not alerted)" if marked else " (normal on this PC since setup, not alerted)"
        out.append({"kind": "sigma", "level": "low" if known else top["level"], "ip": "", "count": len(rows), "first": rows[0]["t"],
                    "pids": sorted({int(d.get("pid") or 0) for d in rows[-3:] if d["t"] > time.time() - FRESH_PID} - {0}),
                    "pidpaths": sorted({(int(d.get("pid") or 0), str(d.get("proc") or "").split(" <- ")[0]) for d in rows[-3:]
                                        if d["t"] > time.time() - FRESH_PID and d.get("pid")}),
                    "last": rows[-1]["t"], "ports": [], "rule": rule, "tactics": tactics, "sample": rows[-1]["details"][:300],
                    "known": known, "marked": marked, "rule_level": top["level"],
                    "proc": rows[-1].get("proc", "") if marked or markable(rows[-1].get("proc", "")) else "",
                    "detail": f"{rule}" + (f" [{', '.join(tactics)}]" if tactics else "")
                              + (why if known else "") + f": {rows[-1]['details'][:200]}"})
    return out


# ---------------------------------------------------------------- what the user checked and marked
def incident_key(i: dict) -> str:
    return f"{i['kind']}|{i['ip']}|{i.get('rule') or (i['detail'][:60] if i['kind'] in ('threat', 'outgoing', 'bait', 'wiped', 'tamper') else '')}"


class Marks:
    """Sigma rule + program pairs the user marked as normal, and incidents the user dismissed (until they happen again)."""

    def __init__(self, ctx: ToolContext):
        self.path = folder(ctx) / "marks.json"

    def load(self) -> dict:
        d = _load(self.path, {})
        return {"normal": list(d.get("normal") or []), "dismissed": dict(d.get("dismissed") or {})}

    def normal(self) -> set[tuple[str, str]]:
        # a bare shell (marked before marks needed the parent program) is too broad: ignored, so its rule alerts again
        return {(m["rule"], m["proc"].lower()) for m in self.load()["normal"]
                if m.get("rule") and m.get("proc") and markable(str(m["proc"]))}

    def apply(self, items: list[dict]) -> None:
        """Dismissed incidents drop to low (a later occurrence brings them back); every incident gets its key."""
        dismissed = self.load()["dismissed"]
        for i in items:
            i["key"] = incident_key(i)
            at = dismissed.get(i["key"])
            if at and i["last"] <= at and i["level"] != "low":
                i.update(level="low", dismissed=True, detail=i["detail"] + " (dismissed by you)")

    def mark_normal(self, rule: str, proc: str, undo: bool = False) -> None:
        d = self.load()
        d["normal"] = [m for m in d["normal"] if (m.get("rule"), str(m.get("proc", "")).lower()) != (rule, proc.lower())]
        if not undo:
            d["normal"].append({"rule": rule, "proc": proc, "at": time.time()})
        _save(self.path, d)

    def dismiss(self, key: str, undo: bool = False) -> None:
        d = self.load()
        d["dismissed"].pop(key, None)
        if not undo:
            d["dismissed"][key] = time.time()
        d["dismissed"] = {k: v for k, v in d["dismissed"].items() if time.time() - v < 30 * 86400}
        _save(self.path, d)


# ---------------------------------------------------------------- copies off this PC
def offsite_dir(cfg: dict) -> Path | None:
    """Where every alert is also written, so wiping this PC's logs can't hide it: a folder a cloud drive
    uploads. "auto" = OneDrive's folder when there is one."""
    import os

    want = str(conf(cfg).get("offsite_folder", "auto") or "")
    if not want:
        return None
    if want == "auto":
        base = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer")
        return Path(base) / "JarvisDefense" if base and Path(base).is_dir() else None
    return Path(want).expanduser()


def copy_offsite(cfg: dict, items: list[dict]) -> str:
    """Append alerts to today's file in the off-PC folder. Returns the folder, or "" when there is none."""
    where = offsite_dir(cfg)
    if not where or not items:
        return str(where or "")
    try:
        where.mkdir(parents=True, exist_ok=True)
        with (where / time.strftime("alerts-%Y-%m-%d.jsonl")).open("a", encoding="utf-8") as f:
            for i in items:
                f.write(json.dumps({k: v for k, v in i.items() if k != "info"} | {"where": (i.get("info") or {}).get("where", ""),
                                                                                  "logged": time.time()}, ensure_ascii=False) + "\n")
    except OSError as e:
        log.info("couldn't copy alerts off the PC: %s", e)
        return ""
    return str(where)


# ---------------------------------------------------------------- gathering
class Watch:
    """Collects and caches; the dashboard screen, the tool and the alert loop all read from here."""

    def __init__(self, ctx: ToolContext, runner: Callable[[int], dict] | None = None,
                 firewall: Callable[[dict], tuple[str, str]] | None = None, lookup: Lookup | None = None,
                 hunt: Hunt | None = None):
        self.ctx = ctx
        self.runner = runner or self._powershell
        self.firewall = firewall or read_firewall
        c = conf(ctx.cfg)
        self.lookup = lookup or Lookup(folder(ctx) / "ipinfo.json", bool(c.get("ip_lookup", True)), token=str(c.get("ipinfo_token") or ""))
        self.hunt = hunt or Hunt(ctx)
        self.cached: tuple[float, int, dict] | None = None
        self.evidence: dict = {}
        self.lock = threading.Lock()

    def _powershell(self, hours: int) -> dict:
        cfg = self.ctx.cfg
        if platform.system() != "Windows":
            return {"unsupported": True}
        import os

        # Windows PowerShell's own module folders only: started from PowerShell 7, it would inherit 7's folders and
        # autoload their PowerShellGet, whose manifest (full of Invoke-WebRequest) trips a Sigma rule every minute.
        sysroot, progfiles = os.environ.get("SystemRoot", r"C:\Windows"), os.environ.get("ProgramFiles", r"C:\Program Files")
        modules = rf"{progfiles}\WindowsPowerShell\Modules;{sysroot}\system32\WindowsPowerShell\v1.0\Modules"
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS_COLLECT], capture_output=True,
                           text=True, timeout=60, env={**os.environ, "PSModulePath": modules, "JD_HOURS": str(hours),
                                                       "JD_BAIT": "|".join(bait_files(cfg))},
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
        hunt = self.hunt.state()
        marks = Marks(self.ctx)
        items += tamper_incidents(raw, since) + sigma_incidents(self.hunt.detections(since), hunt.get("baseline", []), marks.normal())
        from . import netsensors

        mt, mt_src = netsensors.read_maltrail(self.ctx.cfg, since, now)
        su, su_src = netsensors.read_suricata(self.ctx.cfg, since)
        items += netsensors.incidents(mt, su, raw.get("conns") or [], local_kind)
        marks.apply(items)
        items.sort(key=lambda i: i["last"], reverse=True)
        # Everything behind the incidents, for the Info panel (defense_info.py): kept in memory only.
        self.evidence = {"at": now, "since": since, "drops": drops, "raw": raw, "maltrail": mt, "suricata": su,
                         "sigma": self.hunt.detections(since), "items": items}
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
            "sysmon": {"ok": raw.get("sysmon") == "Running",
                       "note": "" if raw.get("sysmon") == "Running" else "Sysmon isn't installed (scripts/defense/setup_deep_defense.ps1)"},
            "sigma": {"ok": bool(hunt.get("ran")) and not hunt.get("note"), "note": hunt.get("note") or ("" if hunt.get("ran") else "first hunt runs a minute after the dashboard starts")},
            "bait": {"ok": bool(bait_files(self.ctx.cfg)) and all(Path(b).exists() for b in bait_files(self.ctx.cfg)),
                     "note": "" if all(Path(b).exists() for b in bait_files(self.ctx.cfg)) else "bait files not made yet (scripts/defense/setup_deep_defense.ps1)"},
        }
        if raw.get("unsupported"):
            for s in sources.values():
                s["note"] = s["note"] or "Windows only"
        sources["maltrail"], sources["suricata"] = mt_src, su_src  # these two can work without Windows (logs, a sensor box)
        counts = Counter(i["kind"] for i in items if not i.get("known"))  # baseline Sigma rules aren't "attacker behaviour"
        counts["tamper"] += counts["wiped"] + counts["bait"]
        return {"level": overall(items), "hours": hours, "at": now, "incidents": items[:300],
                "counts": {"blocked": sum(1 for d in drops if d["t"] >= since), "scans": counts["scan"],
                           "logins": sum(i["count"] for i in items if i["kind"] in ("login", "guessing")),
                           "guessing": counts["guessing"], "threats": counts["threat"],
                           "outgoing": counts["outgoing"], "inbound": counts["inbound"],
                           "sigma": counts["sigma"], "tamper": counts["tamper"], "network": counts["trail"] + counts["ids"]},
                "attackers": len({i["ip"] for i in items if i["ip"] and i["kind"] != "outgoing"}),
                "hourly": hourly(items, [d for d in drops if d["t"] >= since], hours, now),
                "exposed": exposed(raw.get("listen") or []), "talkers": talkers, "blocked_ips": sorted(blocked),
                "sources": sources, "error": raw.get("error", ""), "setup": "scripts/defense/setup_defense.ps1",
                "lookups": bool(conf(self.ctx.cfg).get("ip_lookup", True)),
                "hunt": {"ran": hunt.get("ran", 0), "rules_fired": len({d["rule"] for d in self.hunt.detections(since)}), "baseline": len(hunt.get("baseline", [])),
                         "note": hunt.get("note", "")},
                "bait_files": [{"path": b, "there": Path(b).exists()} for b in bait_files(self.ctx.cfg)],
                "offsite": str(offsite_dir(self.ctx.cfg) or ""), "defender": raw.get("defender"), "sysmon": raw.get("sysmon", "")}


_WATCH: dict[int, Watch] = {}


def watch(ctx: ToolContext) -> Watch:
    w = _WATCH.get(id(ctx))
    if w is None:
        w = _WATCH[id(ctx)] = Watch(ctx)
    return w


# ---------------------------------------------------------------- the screen, the tools, the alerts
def status(ctx: ToolContext, fresh: bool = False) -> dict:
    from . import guardmode

    return {**watch(ctx).report(int(conf(ctx.cfg).get("hours", 24)), fresh=fresh), "guard": guardmode.status(ctx)}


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
             f"{c['threats']} threat(s), {c['outgoing']} unusual outgoing connection(s), {c['sigma']} attacker-behaviour rule(s) fired, "
             f"{c['tamper']} sign(s) of tampering, from {d['attackers']} address(es)."]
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
        return incident_key(i)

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
            where = copy_offsite(self.ctx.cfg, new)
            if where:
                text += f"\n(Copied off this PC to {where}.)"
            self.tell(text)
            from . import guardmode

            try:
                guardmode.on_alarms(self.ctx, new, self.tell)
            except Exception as e:  # the alarm itself already went out
                log.info("guard mode failed: %s", e)
        return [describe(i) for i in new]

    def loop(self) -> None:
        hunt_every = max(60.0, float(conf(self.ctx.cfg).get("hunt_minutes", 10)) * 60)
        last_hunt = 0.0
        while not self.stop.wait(self.every):
            try:
                if time.monotonic() - last_hunt >= hunt_every and hayabusa_exe(self.ctx.cfg):
                    last_hunt = time.monotonic()
                    watch(self.ctx).hunt.run()
                self.check()
            except Exception as e:
                log.info("defense check failed: %s", e)

    def start(self) -> "Alerts":
        threading.Thread(target=self.loop, name="defense-alerts", daemon=True).start()
        return self


def defense_mark(ctx: ToolContext, action: str, rule: str = "", program: str = "", key: str = "") -> str:
    """normal / not_normal: a Sigma rule from one program; dismiss / undismiss: one incident by its key."""
    marks = Marks(ctx)
    w = _WATCH.get(id(ctx))
    if w:
        w.cached = None  # the screen shows the change at once
    if action in ("normal", "not_normal"):
        if not rule or not program:
            return "ERROR: give the rule and the program."
        if action == "normal" and not markable(program):
            return (f"ERROR: {program} is one of Windows' own shells or launchers, which attackers use too. Marking it "
                    "normal would silence this rule for everyone, so it can only be marked together with the program that started it.")
        marks.mark_normal(rule, program, undo=action == "not_normal")
        return (f"'{rule}' from {program} is marked normal: it stays listed but won't alert. The same rule from any other "
                "program still alerts." if action == "normal" else f"'{rule}' from {program} alerts again.")
    if action in ("dismiss", "undismiss"):
        if not key:
            return "ERROR: give the incident's key."
        marks.dismiss(key, undo=action == "undismiss")
        return "Dismissed. It comes back if it happens again." if action == "dismiss" else "Brought back."
    return "ERROR: action is normal, not_normal, dismiss or undismiss."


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
    reg.add(Tool("defense_mark", "Mark a Sigma rule from one program as normal on this PC (it stays listed but stops "
                 "alerting; the same rule from other programs still alerts), or dismiss one incident the user checked "
                 "(it comes back if it happens again). Only when the user says so: this quiets the alarm.",
                 params(["action"], action={"type": "string", "enum": ["normal", "not_normal", "dismiss", "undismiss"]},
                        rule={"type": "string"}, program={"type": "string", "description": "full path of the program"},
                        key={"type": "string", "description": "the incident's key from the Defense screen"}),
                 defense_mark, risk=Risk.CONFIRM, never_auto=True,
                 describe=lambda a: (f"Mark '{a.get('rule', '')}' from {a.get('program', '')} as normal (no alerts)"
                                     if a.get("action") == "normal" else f"Defense: {a.get('action', '')} {a.get('rule') or a.get('key', '')}")))
    from . import guardmode

    guardmode.register(reg)
