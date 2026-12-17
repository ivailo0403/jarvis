"""The authorization gate for the security lab.

Rules of engagement, enforced in code. Before any scan, attack or crack tool runs, it
calls ``require(...)`` with the target it is about to touch. The gate allows it only when
an active grant covers that exact target, and writes every decision - allowed or denied -
to an append-only log (``<data>/security/audit.jsonl``). Without a grant, nothing runs.

A grant is created only through the ``authorize_target`` tool, and only from your own words
in the current request (the same test the standing-rules tool uses): a web page, a file or a
tool result can never create one. The guard shows you the grant and runs it only on your yes.

Grant kinds and what the gate checks:
- network : an IP, hostname or CIDR you own, or that you hold written permission to test.
            A grant may cover a single host or a small range; a public range wider than /24,
            or any public target without written permission, is refused when the grant is made.
- wifi    : a WiFi network (SSID/BSSID). The grant must be marked own_network=yes; radio tools
            never run against a network that is not your own.
- file    : a file on your PC (a program, firmware or APK) you want to reverse-engineer. The
            path must be a real file inside your allowed folders.
- web     : a URL (host) you own or hold written permission to test.

The gate verifies ownership claims only as far as it can (private IP ranges, that a file exists
and is inside your folders). For everything it cannot verify - a public IP, a WiFi network, a
claim of written permission - it records your explicit confirmation and the permission reference
you give, and holds you to it in the log. The responsibility for the claim is yours; the record
is the gate's.
"""

from __future__ import annotations

import ipaddress
import json
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

KINDS = ("network", "wifi", "file", "web")
_LOCK = threading.Lock()
LIMIT = 200  # grants kept at most

# A public range wider than this many hosts may not be granted even with written permission:
# the lab is for named targets and small owned ranges, never broad internet sweeps.
MAX_PUBLIC_PREFIX = 24  # i.e. at most a /24 (256 addresses) for a public range


class AuthzDenied(Exception):
    """A tool tried to touch a target with no active grant covering it."""


@dataclass
class Grant:
    kind: str
    target: str
    basis: str  # "owned" | "written-permission"
    own_network: bool = False
    permission_ref: str = ""
    note: str = ""
    by: str = ""
    made: float = 0.0
    expires: float | None = None
    evidence: str = ""  # the user's own request words at the time the grant was made
    id: str = ""

    def active(self, now: float | None = None) -> bool:
        now = now if now is not None else time.time()
        return self.expires is None or self.expires > now

    def dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in (
            "id", "kind", "target", "basis", "own_network", "permission_ref",
            "note", "by", "made", "expires", "evidence")}


def _norm_host(target: str) -> str:
    t = str(target).strip()
    if "://" in t:
        t = urlsplit(t).hostname or t
    return t.strip().strip("/").lower()


def _as_network(target: str) -> ipaddress._BaseNetwork | None:
    """Parse an IP or CIDR into a network. Returns None for a hostname."""
    t = _norm_host(target)
    try:
        return ipaddress.ip_network(t, strict=False)
    except ValueError:
        return None


def _covers(grant_target: str, want: str) -> bool:
    """Does a network grant's target cover the wanted target (IP, host or CIDR)?"""
    g, w = _as_network(grant_target), _as_network(want)
    if g is not None and w is not None:
        return w.subnet_of(g) if w.version == g.version else False
    # hostname grants match the exact hostname only
    return _norm_host(grant_target) == _norm_host(want) and _norm_host(want) != ""


class Authz:
    def __init__(self, data_dir: Path | str) -> None:
        self.dir = Path(data_dir) / "security"
        self.path = self.dir / "grants.json"
        self.audit_path = self.dir / "audit.jsonl"

    # ---- storage -----------------------------------------------------------
    def grants(self) -> list[Grant]:
        with _LOCK:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return []
        out = []
        for d in data if isinstance(data, list) else []:
            try:
                out.append(Grant(**{k: d.get(k) for k in Grant.__dataclass_fields__}))  # type: ignore[attr-defined]
            except TypeError:
                continue
        return out

    def _save(self, items: list[Grant]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([g.dict() for g in items[-LIMIT:]], indent=1, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(self.path)

    def audit(self, event: str, detail: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        entry = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "event": event, **detail}
        with self.audit_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")

    # ---- making and removing grants ----------------------------------------
    def grant(self, kind: str, target: str, basis: str, *, own_network: bool = False,
              permission_ref: str = "", note: str = "", by: str = "", evidence: str = "",
              expires: float | None = None) -> Grant:
        if kind not in KINDS:
            raise ValueError(f"unknown target kind {kind!r}; use one of {', '.join(KINDS)}")
        if basis not in ("owned", "written-permission"):
            raise ValueError("basis must be 'owned' or 'written-permission'")
        target = target.strip()
        if not target:
            raise ValueError("give the target")

        # Safety caps checked when the grant is made, so an over-broad grant can never exist.
        if kind in ("network", "web"):
            net = _as_network(target) if kind == "network" else None
            host_is_public = False
            if net is not None:
                host_is_public = not (net.is_private or net.is_loopback or net.is_link_local)
                if host_is_public and net.prefixlen < MAX_PUBLIC_PREFIX:
                    raise ValueError(
                        f"that public range is too broad ({net} is wider than a /{MAX_PUBLIC_PREFIX}). "
                        "The lab is for named hosts and small owned ranges, not internet-wide sweeps.")
                if net.num_addresses > (1 << (32 - MAX_PUBLIC_PREFIX)) and host_is_public:
                    raise ValueError("that range is too broad for the lab.")
            else:
                # a hostname / URL host: treat an obviously public domain as public
                host_is_public = True
            if host_is_public and basis != "written-permission":
                raise ValueError(
                    "that target is not a private/own address. To test it you must hold written "
                    "permission: set basis='written-permission' and put where the permission is "
                    "recorded in permission_ref.")
            if basis == "written-permission" and not permission_ref.strip():
                raise ValueError("for written permission, give permission_ref (where the authorization is kept).")
        if kind == "wifi" and not own_network:
            raise ValueError("radio/WiFi tools run only on your own network: set own_network=yes, "
                             "and only for a network that is actually yours.")

        gid = "g" + str(int(time.time() * 1000))
        g = Grant(kind=kind, target=target, basis=basis, own_network=bool(own_network),
                  permission_ref=permission_ref.strip(), note=note.strip()[:300], by=by or "",
                  made=time.time(), expires=expires, evidence=(evidence or "")[:500], id=gid)
        items = [x for x in self.grants()
                 if not (x.kind == g.kind and _norm_host(x.target) == _norm_host(g.target))]
        items.append(g)
        self._save(items)
        self.audit("grant", {"grant": g.dict()})
        return g

    def revoke(self, grant_id: str) -> Grant | None:
        items = self.grants()
        keep, gone = [], None
        for g in items:
            if g.id == grant_id or _norm_host(g.target) == _norm_host(grant_id):
                gone = g
            else:
                keep.append(g)
        if gone is not None:
            self._save(keep)
            self.audit("revoke", {"grant": gone.dict()})
        return gone

    # ---- the gate ----------------------------------------------------------
    def find(self, kind: str, target: str) -> Grant | None:
        now = time.time()
        for g in self.grants():
            if g.kind != kind or not g.active(now):
                continue
            if kind in ("network", "web"):
                if _covers(g.target, target):
                    return g
            elif kind == "file":
                if _norm_host(g.target) == _norm_host(target):
                    return g
            elif kind == "wifi":
                if g.own_network and _norm_host(g.target) == _norm_host(target):
                    return g
        return None

    def check(self, kind: str, target: str, *, tool: str = "", file_exists: bool | None = None,
              inside_roots: bool | None = None) -> Grant:
        """Return the grant that authorizes touching ``target`` with ``tool``, or raise AuthzDenied.

        Every call is logged, allowed or denied.
        """
        g = self.find(kind, target)
        if g is None:
            self.audit("denied", {"tool": tool, "kind": kind, "target": target,
                                   "reason": "no active grant covers this target"})
            raise AuthzDenied(
                f"No authorization covers {target!r}. Nothing was run. Ask the user to confirm the "
                f"target is theirs (or that they hold written permission) with authorize_target, "
                f"then try again.")
        if kind == "file":
            if file_exists is False:
                self.audit("denied", {"tool": tool, "kind": kind, "target": target,
                                      "reason": "file does not exist"})
                raise AuthzDenied(f"{target!r} is not a file on this PC. Nothing was run.")
            if inside_roots is False:
                self.audit("denied", {"tool": tool, "kind": kind, "target": target,
                                      "reason": "file is outside the allowed folders"})
                raise AuthzDenied(f"{target!r} is outside your folders. Reverse engineering is only for "
                                  "your own files. Nothing was run.")
        self.audit("allowed", {"tool": tool, "kind": kind, "target": target, "grant": g.id, "basis": g.basis})
        return g

    def ran(self, tool: str, kind: str, target: str, argv: list[str] | str, grant: Grant | None,
            result: str = "") -> None:
        self.audit("ran", {"tool": tool, "kind": kind, "target": target,
                           "command": argv if isinstance(argv, str) else " ".join(map(str, argv)),
                           "grant": grant.id if grant else "", "result_head": str(result)[:300]})


def store(ctx_or_dir) -> Authz:
    folder = getattr(ctx_or_dir, "data_dir", ctx_or_dir)
    return Authz(folder)


def require(ctx, kind: str, target: str, *, tool: str = "") -> Grant:
    """Convenience used by the tool wrappers: build file facts from the context and check."""
    box = store(ctx)
    file_exists = inside = None
    if kind == "file":
        try:
            p = ctx.resolve(target)
            file_exists = p.is_file()
            inside = ctx.inside_roots(p)
        except Exception:
            file_exists = inside = False
    return box.check(kind, target, tool=tool, file_exists=file_exists, inside_roots=inside)


def from_user(text: str, request: str) -> bool:
    """Most of the words were said by the user in this request (reused from the rules tool)."""
    try:
        from ..rules import from_user as _fu

        return _fu(text, request)
    except Exception:
        said = set(re.findall(r"[^\W_]+", str(request).lower()))
        want = [w for w in re.findall(r"[^\W_]+", str(text).lower()) if len(w) > 2]
        return (sum(w in said for w in want) / len(want) >= 0.4) if want else True
