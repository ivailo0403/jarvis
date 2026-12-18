"""Network sensors for the Defense screen: Maltrail and Suricata.

- Maltrail (github.com/stamparm/maltrail) runs on this PC (scripts/defense/setup_maltrail.ps1) and flags traffic
  to and from known-bad addresses and domains: malware command servers, phishing, crypto-miners, known attackers.
  It writes one line per hit under C:\\ProgramData\\Maltrail\\logs, one file a day; JARVIS reads them.
- Suricata (suricata.io) is a full network IDS. It belongs on an always-on sensor box that sees the whole home
  network (scripts/defense/sensor/setup_sensor.sh, docs/DEFENSE.md); JARVIS reads its alerts from a file
  (`defense.suricata_eve`, for example a shared folder) or over SSH with a read-only key
  (`defense.suricata_ssh: user@host[:port]`).

Both become incidents like the rest of the Defense screen: "trail" (Maltrail) and "ids" (Suricata). A hit whose
address this PC is talking to right now carries that program's pid, so Guard mode can freeze it.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

MALTRAIL_LOGS = Path(r"C:\ProgramData\Maltrail\logs")
TAIL_BYTES = 8 << 20  # read at most the last 8 MB of a log
SSH_EVERY = 60.0  # seconds between reads from the sensor box

# Maltrail's own severity rule (REMOTE_SEVERITY_REGEX in its maltrail.conf), so the levels match its own alerts.
SEVERITY = re.compile(
    r"(?P<high>(remote )?custom\)|malwaredomainlist|malware(?! (distribution|site))|adversary|ransomware)"
    r"|(?P<medium>potential malware site|malware distribution|c2 cert|iot-malware|potential infection)"
    r"|(?P<low>mass scanner|reputation|attacker|spammer|compromised|crawler|scanning|\(suspicious\) \(heuristic\))", re.I)
OWN_LOOKUPS = ("ipinfo.io",)  # the Defense screen's own IP look-ups (defense.ip_lookup), which reputation lists flag
FIELDS = ("time", "sensor", "src", "sport", "dst", "dport", "proto", "type", "trail", "info", "ref")


def conf(cfg: dict) -> dict:
    return cfg.get("defense") or {}


def maltrail_dir(cfg: dict) -> Path:
    return Path(str(conf(cfg).get("maltrail_logs") or MALTRAIL_LOGS))


def _tail(path: Path, limit: int = TAIL_BYTES) -> list[str]:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - limit))
            data = f.read()
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[1:] if size > limit and lines else lines  # the first line may be cut


def _split(line: str) -> list[str]:
    lex = shlex.shlex(line, posix=True)
    lex.whitespace_split, lex.escape, lex.commenters = True, "", ""
    try:
        return list(lex)
    except ValueError:
        return line.split()


def severity(info: str, ref: str) -> str:
    m = SEVERITY.search(f"{info} {ref}")
    if not m:
        return "medium"
    return next(k for k in ("high", "medium", "low") if m.group(k))


def parse_maltrail(lines: list[str]) -> list[dict]:
    """Maltrail event lines (text or LOCAL_LOG_FORMAT json) into hits."""
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if line.startswith("{"):
            try:
                d = json.loads(line)
                t = float(d.get("timestamp") or 0)
                row = {k: str(d.get(j) if d.get(j) is not None else "-") for k, j in
                       (("src", "src_ip"), ("sport", "src_port"), ("dst", "dst_ip"), ("dport", "dst_port"), ("proto", "proto"),
                        ("type", "type"), ("trail", "trail"), ("info", "info"), ("ref", "reference"))}
            except (ValueError, TypeError):
                continue
        else:
            parts = _split(line)
            if len(parts) < len(FIELDS):
                continue
            row = dict(zip(FIELDS, parts[:len(FIELDS)]))
            try:
                t = datetime.strptime(row["time"][:19], "%Y-%m-%d %H:%M:%S").timestamp()
            except ValueError:
                continue
        row = {k: ("" if v == "-" else v) for k, v in row.items()}
        out.append({**row, "t": t, "level": severity(row.get("info", ""), row.get("ref", ""))})
    return out


def read_maltrail(cfg: dict, since: float, now: float | None = None) -> tuple[list[dict], dict]:
    d = maltrail_dir(cfg)
    if not d.is_dir():
        return [], {"ok": False, "note": "not installed (scripts/defense/setup_maltrail.ps1)"}
    now = now or time.time()
    days = sorted({time.strftime("%Y-%m-%d", time.localtime(t)) for t in range(int(since), int(now) + 86400, 86400)})
    lines: list[str] = []
    for day in days[-8:]:
        lines += _tail(d / f"{day}.log")
    logs = sorted(d.glob("*.log"))
    fresh = any(p.stat().st_mtime > now - 3 * 86400 for p in logs) if logs else False
    hits = [h for h in parse_maltrail(lines) if h["t"] >= since]
    note = "" if logs else "installed, no hits logged yet (nothing bad seen, or the sensor isn't running)"
    return hits, {"ok": True, "note": note if not fresh else ""}


# ---------------------------------------------------------------- Suricata
SURI_LEVEL = {1: "high", 2: "medium"}


def parse_eve(lines: list[str]) -> list[dict]:
    """Suricata eve.json alert lines into hits (other event types are skipped)."""
    out = []
    for line in lines:
        if '"alert"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("event_type") != "alert":
            continue
        a = d.get("alert") or {}
        try:
            t = datetime.fromisoformat(str(d.get("timestamp", "")).replace("Z", "+00:00")[:32]).timestamp()
        except ValueError:
            continue
        try:
            sev = int(a.get("severity") or 3)
        except (TypeError, ValueError):
            sev = 3
        out.append({"t": t, "src": str(d.get("src_ip") or ""), "sport": str(d.get("src_port") or ""), "dst": str(d.get("dest_ip") or ""),
                    "dport": str(d.get("dest_port") or ""), "proto": str(d.get("proto") or ""), "sid": a.get("signature_id"),
                    "signature": str(a.get("signature") or "?"), "category": str(a.get("category") or ""),
                    "action": str(a.get("action") or ""), "level": SURI_LEVEL.get(sev, "low"), "sensor": str(d.get("host") or "")})
    return out


_SSH_CACHE: dict[str, tuple[float, list[str], str]] = {}
_SSH_LOCK = threading.Lock()


def _ssh_lines(target: str, key: str, runner=subprocess.run) -> tuple[list[str], str]:
    m = re.fullmatch(r"([A-Za-z0-9._-]+)@([A-Za-z0-9.\-:\[\]]+?)(?::(\d+))?", target.strip())
    if not m:
        return [], "defense.suricata_ssh should look like user@host or user@host:port"
    user, host, port = m.group(1), m.group(2).strip("[]"), m.group(3) or "22"
    with _SSH_LOCK:
        hit = _SSH_CACHE.get(target)
        if hit and time.time() - hit[0] < SSH_EVERY:
            return hit[1], hit[2]
        cmd = ["ssh", "-p", port, "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=accept-new"]
        if key:
            cmd += ["-i", key]
        cmd += [f"{user}@{host}", "alerts"]  # the sensor's key only allows one fixed command (setup_sensor.sh)
        try:
            r = runner(cmd, capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace",
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            lines, note = (r.stdout.splitlines(), "") if r.returncode == 0 else ([], f"the sensor box didn't answer ({(r.stderr or '').strip()[:120] or r.returncode})")
        except FileNotFoundError:
            lines, note = [], "ssh isn't installed on this PC (Windows' OpenSSH client)"
        except subprocess.TimeoutExpired:
            lines, note = [], "the sensor box didn't answer in time"
        _SSH_CACHE[target] = (time.time(), lines, note)
        return lines, note


def read_suricata(cfg: dict, since: float, runner=subprocess.run) -> tuple[list[dict], dict]:
    c = conf(cfg)
    eve, target = str(c.get("suricata_eve") or ""), str(c.get("suricata_ssh") or "")
    if not eve and not target:
        return [], {"ok": False, "note": "needs a sensor box that sees the home network (docs/DEFENSE.md, Suricata)"}
    lines: list[str] = []
    note = ""
    if eve:
        p = Path(eve)
        if p.is_file():
            lines += _tail(p)
        else:
            note = f"can't read {eve}"
    if target:
        key = str(c.get("suricata_key") or "")
        if key and not Path(key).is_absolute():
            from ..config import PROJECT_DIR

            key = str(PROJECT_DIR / key)
        more, why = _ssh_lines(target, key, runner)
        lines += more
        note = note or why
    hits = [h for h in parse_eve(lines) if h["t"] >= since]
    return hits, {"ok": not note, "note": note}


# ---------------------------------------------------------------- hits into incidents
def _remote(src: str, dst: str, local_kind) -> str:
    for ip in (dst, src) if local_kind(src) else (src, dst):
        if ip and not local_kind(ip):
            return ip
    return ""


def incidents(maltrail: list[dict], suricata: list[dict], conns: list[dict], local_kind) -> list[dict]:
    """Group hits by what was hit and the other side's address; attach the program if this PC is talking to it now."""
    from collections import defaultdict

    LV = ("info", "low", "medium", "high")
    by_remote: dict[str, list[dict]] = defaultdict(list)
    for c in conns or []:
        by_remote[str(c.get("remote", ""))].append(c)
    groups: dict[tuple, list[dict]] = defaultdict(list)
    ignore = {t.lower() for t in OWN_LOOKUPS}
    for h in maltrail:
        if str(h.get("trail") or "").lower() in ignore:
            continue  # JARVIS's own address look-ups for the Defense map
        ip = _remote(h.get("src", ""), h.get("dst", ""), local_kind)
        if h.get("type") == "DNS":
            ip = ""  # the other side of a DNS hit is the DNS server, not the bad host
        groups[("trail", h.get("trail") or ip, ip)].append(h)
    for h in suricata:
        ip = _remote(h.get("src", ""), h.get("dst", ""), local_kind)
        groups[("ids", h.get("signature"), ip)].append(h)
    out = []
    for (kind, what, ip), rows in groups.items():
        rows.sort(key=lambda r: r["t"])
        top = max(rows, key=lambda r: LV.index(r["level"]))["level"]
        last = rows[-1]
        live = by_remote.get(ip, []) if ip else []
        if kind == "trail":
            detail = f"{last.get('type') or 'trail'} {what}: {last.get('info') or 'known bad'}" + (f" ({last.get('ref')})" if last.get("ref") else "")
        else:
            detail = f"{what}" + (f" [{last.get('category')}]" if last.get("category") else "") + (f" seen by {last['sensor']}" if last.get("sensor") else "")
        if live:
            detail += "; talking to it now: " + ", ".join(sorted({str(c.get('name') or '?') for c in live}))
        out.append({"kind": kind, "level": top, "ip": ip, "count": len(rows), "first": rows[0]["t"], "last": last["t"],
                    "ports": sorted({r.get("dport") or "" for r in rows} - {""})[:8], "trail": what if kind == "trail" else "",
                    "rule": what, "detail": detail[:400],
                    "pids": sorted({int(c.get("pid") or 0) for c in live} - {0}),
                    "pidpaths": sorted({(int(c.get("pid") or 0), str(c.get("path") or c.get("name") or "")) for c in live if c.get("pid")}),
                    "procs": sorted({str(c.get("path") or "") for c in live} - {""})})
    return out
