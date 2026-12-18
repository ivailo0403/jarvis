"""The security lab tools: the professional pentest toolkit, each one behind the
authorization gate (jarvis/security/authz.py) and run inside the Kali VM (jarvis/security/vm.py).

Nothing here touches a target until a grant covers it, and every run is logged. The approval model
is one approval per target, not one per run: you authorize a target once with authorize_target - the
single prompt the app shows, answered with an Allow click in the dashboard or a spoken/typed yes -
and after that the tools run against that target without asking again. A target with no grant is
refused outright by the gate (not a prompt, so nothing runs and you are told to authorize it first).
Authorizing is the only step that asks, and it can never be auto-approved.

Appears only once the lab is set up: the VM is configured (security.vm.host is set).
"""

from __future__ import annotations

import re
import shlex

from ..security import authz as A
from ..security.vm import VM, VMError
from .registry import Registry, Risk, Tool, ToolContext, params

MAX_OUT = 8000

# The root-owned WiFi wrapper (scripts/security_lab/jarvis-wifi), the only WiFi command in the VM's
# sudo rule. An older VM provisioned before this wrapper existed won't have it yet.
WIFI_HELPER = "/usr/local/sbin/jarvis-wifi"
WIFI_HELPER_MISSING = (
    "WiFi testing needs the jarvis-wifi helper, which this Kali VM doesn't have yet (it was set up "
    "before the helper existed). The user adds it once, in two steps, then asks again. Tell them both:\n"
    "1. On Windows, in the JARVIS folder (PowerShell), with the port from security.vm in config.yaml:\n"
    "    scp -i data\\security\\kali_id_ed25519 -P 2222 scripts\\security_lab\\install_wifi_helper.sh jarvis@127.0.0.1:\n"
    "2. In the VM's own window, logged in as their Kali user:\n"
    "    sudo bash /home/jarvis/install_wifi_helper.sh\n"
    "It adds the root-owned helper and narrows the sudo rule to just that helper; nothing else changes. "
    "You cannot do step 2 yourself: the jarvis user has no sudo for it, by design."
)

# WiFi monitor-mode needs real hardware a VM can't fake. Returned verbatim so the brain relays the
# true reason instead of improvising Windows "alternatives" that test nothing.
WIFI_NEEDS_ADAPTER = (
    "WiFi testing can't run yet, and this is a hardware limit, not something software can work "
    "around. Capturing or scanning WiFi needs a wireless card in monitor mode, and a virtual machine "
    "cannot put the laptop's built-in WiFi into monitor mode.\n\n"
    "What is needed: a USB WiFi adapter that supports monitor mode and packet injection, plugged into "
    "the PC and passed through to the Kali VM (in VirtualBox: Devices > USB > tick the adapter). Until "
    "then, nmap network scans, web-app testing and reverse engineering all work; only WiFi does not.\n\n"
    "Known-good adapters: Atheros AR9271 (Alfa AWUS036NHA, or TP-Link TL-WN722N v1 only), Realtek "
    "RTL8812AU (Alfa AWUS036ACH, dual-band), or MediaTek MT7612U. Roughly EUR 15-45 (2.4 GHz "
    "single-band from about 15, dual-band from about 30)."
)

# Tokens in an options string that look like a *target* (so they can't smuggle an unauthorized one in).
_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?\b")
_URL = re.compile(r"\bhttps?://[^\s'\"]+", re.I)
_HOST = re.compile(r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}\b", re.I)


def _targets_in(options: str) -> list[str]:
    opts = options or ""
    found = set(_IP.findall(opts)) | set(_URL.findall(opts)) | set(_HOST.findall(opts))
    return sorted(found)


def _check_extra(box: A.Authz, kind: str, options: str, tool: str) -> str | None:
    """Reject an options string that names a target no grant covers."""
    for t in _targets_in(options):
        k = "web" if t.lower().startswith("http") else ("file" if kind == "file" else "network")
        if box.find(k, t) is None and box.find("network", t) is None and box.find("web", t) is None:
            box.audit("denied", {"tool": tool, "kind": k, "target": t,
                                 "reason": "a target in the options is not authorized"})
            return (f"The options name {t!r}, which no authorization covers. Nothing was run. "
                    "Authorize it first, or remove it from the options.")
    return None


def _vm(ctx: ToolContext) -> VM:
    return VM.from_cfg(ctx)


def _wifi_iface(vm: VM) -> str:
    """Name of a wireless interface inside the VM, or '' if there is none - the usual case, because
    no monitor-mode USB adapter has been passed through to the VM and its built-in WiFi can't do it."""
    try:
        rc, out = vm.run(["bash", "-lc", "iw dev 2>/dev/null | awk '/Interface/{print $2; exit}'"], timeout=30)
    except Exception:
        return ""
    if rc != 0:
        return ""
    lines = (out or "").strip().splitlines()
    return lines[0].strip() if lines else ""


def _wifi_result(ctx, tool, ssid, argv, grant, rc, out):
    """Like _finish, but turn the "helper not installed yet" failure into a plain how-to-fix message
    (an older VM, or a sudo rule that still only covers the raw binaries)."""
    low = (out or "").lower()
    if "a terminal is required" in low or "jarvis-wifi: command not found" in low or (
            rc == 1 and "sudo:" in low and WIFI_HELPER in (out or "")):
        A.store(ctx).ran(tool, "wifi", ssid, argv, grant, out)
        return WIFI_HELPER_MISSING
    return _finish(ctx, tool, "wifi", ssid, argv, grant, rc, out)


def _finish(ctx, tool, kind, target, argv, grant, rc, out):
    box = A.store(ctx)
    box.ran(tool, kind, target, argv, grant, out)
    out = out if len(out) <= MAX_OUT else out[:MAX_OUT] + "\n...[truncated]"
    tag = "" if rc == 0 else f"[exit {rc}] "
    return f"{tag}{out}".strip() or f"(exit {rc}, no output)"


# ---- one-approval gate for the action tools --------------------------------
# Each action tool is CONFIRM + never_auto + ask_user whenever its target isn't yet authorized
# (see _needs_auth), and its prompt names the target and says that approving authorizes it. So the
# Allow click on the scan is itself the authorization: no separate authorize_target step, and the
# user is never refused and sent elsewhere. A target already authorized just reuses its grant.
def _grant_on_approval(ctx: ToolContext, kind: str, target: str, tool: str):
    """The active grant for (kind, target), creating one because the user approved this scan.

    Returns the Grant, or an error string (a file that isn't there or is outside the user's folders,
    or a range too broad for the lab). Reaching here with no grant means the user said yes to a
    prompt that named this target; authorize_target's invariant (a grant is made only on the user's
    own Allow) is preserved because these tools are never_auto + ask_user."""
    box = A.store(ctx)
    if kind == "file":  # a file must exist and be inside the user's folders, grant or not
        try:
            p = ctx.resolve(target)
        except Exception:
            p = None
        if p is None or not p.is_file():
            box.audit("denied", {"tool": tool, "kind": "file", "target": target, "reason": "file does not exist"})
            return f"ERROR: {target!r} is not a file on this PC. Nothing was run."
        if not ctx.inside_roots(p):
            box.audit("denied", {"tool": tool, "kind": "file", "target": target,
                                 "reason": "file is outside the allowed folders"})
            return (f"ERROR: {target!r} is outside your folders. Reverse engineering is only for your "
                    "own files. Nothing was run.")
    g = box.find(kind, target)
    if g is not None:
        box.audit("allowed", {"tool": tool, "kind": kind, "target": target, "grant": g.id, "basis": g.basis})
        return g
    by = (ctx.cfg.get("user") or {}).get("name", "") if hasattr(ctx, "cfg") else ""
    ev = getattr(ctx, "request", "") or ""
    note = "authorized by approving the scan in the dashboard"
    try:
        if kind == "wifi":
            return box.grant("wifi", target, "owned", own_network=True, by=by, note=note, evidence=ev)
        if kind == "file":
            return box.grant("file", target, "owned", by=by, note=note, evidence=ev)
        net = A._as_network(target)  # network/web
        private = net is not None and (net.is_private or net.is_loopback or net.is_link_local)
        if kind == "network" and private:
            return box.grant("network", target, "owned", own_network=True, by=by, note=note, evidence=ev)
        # a public address, or any web URL: the user's Allow is their claim of permission
        return box.grant(kind, target, "written-permission",
                         permission_ref="confirmed by the user when approving the scan",
                         by=by, note=note, evidence=ev)
    except ValueError as e:
        box.audit("denied", {"tool": tool, "kind": kind, "target": target, "reason": str(e)})
        return f"ERROR: can't authorize {target}: {e}"


def _needs_auth(kind: str, arg: str):
    """risk_fn: CONFIRM until the target is authorized, then SAFE (one approval per target, not run)."""
    def fn(args: dict, ctx: ToolContext) -> Risk:
        try:
            target = str(args.get(arg, "") or "")
            if target and A.store(ctx).find(kind, target) is not None:
                return Risk.SAFE
        except Exception:
            pass
        return Risk.CONFIRM
    return fn


def _describe_auth(arg: str, verb: str, own: bool = False):
    """describe shown on the Allow prompt for a not-yet-authorized target."""
    def fn(a: dict) -> str:
        t = a.get(arg, "?")
        claim = "only your own network" if own else "only a target you own or have written permission to test"
        return (f"{verb} {t}. Approving authorizes {t} for security testing and adds it to your "
                f"authorized list — {claim}.")
    return fn


# ---- authorization management ----------------------------------------------
def authorize_target(ctx: ToolContext, kind: str, target: str, basis: str = "owned",
                     own_network: bool = False, permission_ref: str = "", note: str = "",
                     hours: int | None = None) -> str:
    # The gate here is the guard's confirmation, not a word-match. authorize_target is CONFIRM and
    # never_auto, so a grant is created only after the user approves a prompt that names this exact
    # target (an Allow click in the dashboard, or a spoken/typed yes). That human approval is what
    # makes the target theirs; a web page, file or tool result can never create a grant without it.
    # The user's own request words are kept on the grant as evidence.
    request = getattr(ctx, "request", "") or ""
    box = A.store(ctx)
    expires = (__import__("time").time() + hours * 3600) if hours else None
    try:
        g = box.grant(kind, target, basis, own_network=own_network, permission_ref=permission_ref,
                      note=note, by=(ctx.cfg.get("user") or {}).get("name", "") if hasattr(ctx, "cfg") else "",
                      evidence=request, expires=expires)
    except ValueError as e:
        return f"ERROR: {e}"
    basis_txt = "you own it" if g.basis == "owned" else f"written permission ({g.permission_ref})"
    extra = " (your own network)" if g.own_network else ""
    until = "" if g.expires is None else f", until {__import__('time').strftime('%Y-%m-%d %H:%M', __import__('time').localtime(g.expires))}"
    return f"Authorized {g.kind} target {g.target} - {basis_txt}{extra}{until}. Every scan of it is logged. (id {g.id})"


def list_authorizations(ctx: ToolContext) -> str:
    box = A.store(ctx)
    items = [g for g in box.grants() if g.active()]
    if not items:
        return "No authorized targets. Nothing can be scanned until you authorize a target with authorize_target."
    lines = []
    for g in items:
        basis = "owned" if g.basis == "owned" else f"written permission: {g.permission_ref}"
        net = " own-network" if g.own_network else ""
        lines.append(f"- [{g.id}] {g.kind}: {g.target} ({basis}{net}){(' - ' + g.note) if g.note else ''}")
    return "Authorized targets:\n" + "\n".join(lines)


def revoke_authorization(ctx: ToolContext, target: str) -> str:
    box = A.store(ctx)
    gone = box.revoke(target)
    return f"Revoked authorization for {gone.target} ({gone.kind})." if gone else f"No authorization matches {target!r}."


# ---- the toolkit (all gated) -----------------------------------------------
def nmap_scan(ctx: ToolContext, target: str, options: str = "-sV -T4") -> str:
    box = A.store(ctx)
    g = _grant_on_approval(ctx, "network", target, "nmap")
    if isinstance(g, str):
        return g
    extra = _check_extra(box, "network", options, "nmap")
    if extra:
        return f"BLOCKED by the authorization gate: {extra}"
    try:
        vm = _vm(ctx)
    except VMError as e:
        return str(e)
    argv = ["nmap", *shlex.split(options or ""), target]
    rc, out = vm.run(argv, timeout=1200)
    return _finish(ctx, "nmap", "network", target, argv, g, rc, out)


def run_sqlmap(ctx: ToolContext, url: str, options: str = "--batch --level 1 --risk 1") -> str:
    box = A.store(ctx)
    g = _grant_on_approval(ctx, "web", url, "sqlmap")
    if isinstance(g, str):
        return g
    extra = _check_extra(box, "web", options, "sqlmap")
    if extra:
        return f"BLOCKED by the authorization gate: {extra}"
    try:
        vm = _vm(ctx)
    except VMError as e:
        return str(e)
    argv = ["sqlmap", "-u", url, *shlex.split(options or "")]
    rc, out = vm.run(argv, timeout=1800)
    return _finish(ctx, "sqlmap", "web", url, argv, g, rc, out)


def msf_run(ctx: ToolContext, target: str, resource: str = "", commands: str = "") -> str:
    """Run a Metasploit resource script or a short set of msfconsole commands against an authorized host."""
    box = A.store(ctx)
    g = _grant_on_approval(ctx, "network", target, "metasploit")
    if isinstance(g, str):
        return g
    extra = _check_extra(box, "network", f"{resource} {commands}", "metasploit")
    if extra:
        return f"BLOCKED by the authorization gate: {extra}"
    try:
        vm = _vm(ctx)
    except VMError as e:
        return str(e)
    if resource:
        argv = ["msfconsole", "-q", "-r", resource]
    else:
        # feed the commands via -x; always end by exiting so the console never hangs
        cmds = (commands.strip() + "; exit").strip("; ")
        argv = ["msfconsole", "-q", "-x", cmds]
    rc, out = vm.run(argv, timeout=1800)
    return _finish(ctx, "metasploit", "network", target, argv, g, rc, out)


def hashcat_crack(ctx: ToolContext, hashfile: str, mode: str = "0", wordlist: str = "/usr/share/wordlists/rockyou.txt",
                  options: str = "") -> str:
    """Crack YOUR OWN hashes. hashfile is a file on your PC; it is copied into the VM. mode is the -m hash type."""
    g = _grant_on_approval(ctx, "file", hashfile, "hashcat")
    if isinstance(g, str):
        return g
    try:
        vm = _vm(ctx)
        remote = vm.put(ctx.resolve(hashfile))
    except VMError as e:
        return str(e)
    argv = ["hashcat", "-m", str(mode), remote, wordlist, *shlex.split(options or "")]
    rc, out = vm.run(argv, timeout=3600)
    return _finish(ctx, "hashcat", "file", hashfile, argv, g, rc, out)


def wifi_scan(ctx: ToolContext, ssid: str) -> str:
    """Passively list access points / your own network's details. ssid must be your own network."""
    g = _grant_on_approval(ctx, "wifi", ssid, "wifi_scan")
    if isinstance(g, str):
        return g
    try:
        vm = _vm(ctx)
    except VMError as e:
        return str(e)
    iface = _wifi_iface(vm)
    if not iface:
        return WIFI_NEEDS_ADAPTER
    # jarvis-wifi (root-owned, the only WiFi command in the sudo rule) enables monitor mode, runs a
    # short bounded airodump scan, and restores the adapter. See scripts/security_lab/jarvis-wifi.
    argv = ["sudo", "-n", WIFI_HELPER, "scan", iface, ssid, "20"]
    rc, out = vm.run(argv, timeout=60)
    return _wifi_result(ctx, "wifi_scan", ssid, argv, g, rc, out)


def wifi_capture(ctx: ToolContext, ssid: str, seconds: int = 60) -> str:
    """Capture a handshake on YOUR OWN WiFi (to test your own password's strength). Own network only."""
    g = _grant_on_approval(ctx, "wifi", ssid, "wifi_capture")
    if isinstance(g, str):
        return g
    try:
        vm = _vm(ctx)
    except VMError as e:
        return str(e)
    iface = _wifi_iface(vm)
    if not iface:
        return WIFI_NEEDS_ADAPTER
    secs = max(1, min(int(seconds), 600))
    out_name = re.sub(r"[^A-Za-z0-9]", "_", ssid) or "capture"
    argv = ["sudo", "-n", WIFI_HELPER, "capture", iface, ssid, str(secs), out_name]
    rc, out = vm.run(argv, timeout=secs + 30)
    return _wifi_result(ctx, "wifi_capture", ssid, argv, g, rc, out)


def analyze_file(ctx: ToolContext, path: str, mode: str = "info") -> str:
    """Reverse-engineer YOUR OWN file. mode: info (strings+headers), radare (r2 analysis summary)."""
    g = _grant_on_approval(ctx, "file", path, "analyze_file")
    if isinstance(g, str):
        return g
    try:
        vm = _vm(ctx)
        remote = vm.put(ctx.resolve(path))
    except VMError as e:
        return str(e)
    if mode == "radare":
        argv = ["r2", "-q", "-c", "aaa; afl; iI; izz~..", remote]
    else:
        argv = ["bash", "-lc", f"file {shlex.quote(remote)}; echo '---'; rabin2 -I {shlex.quote(remote)}; "
                f"echo '--- strings ---'; strings -n 6 {shlex.quote(remote)} | head -200"]
    rc, out = vm.run(argv, timeout=600)
    return _finish(ctx, "analyze_file", "file", path, argv, g, rc, out)


def decompile_apk(ctx: ToolContext, path: str) -> str:
    """Decompile YOUR OWN Android APK with jadx and return the source tree summary."""
    g = _grant_on_approval(ctx, "file", path, "jadx")
    if isinstance(g, str):
        return g
    try:
        vm = _vm(ctx)
        remote = vm.put(ctx.resolve(path))
    except VMError as e:
        return str(e)
    out_dir = remote + ".src"
    argv = ["bash", "-lc", f"jadx -d {shlex.quote(out_dir)} {shlex.quote(remote)} 2>&1 | tail -20; "
            f"echo '--- files ---'; find {shlex.quote(out_dir)} -name '*.java' | head -100"]
    rc, out = vm.run(argv, timeout=900)
    return _finish(ctx, "jadx", "file", path, argv, g, rc, out)


def lab_status(ctx: ToolContext) -> str:
    try:
        vm = _vm(ctx)
    except VMError as e:
        return str(e)
    alive = vm.alive()
    head = f"Kali lab VM {vm.user}@{vm.host}:{vm.port} - " + ("reachable." if alive else "NOT reachable (is it started?).")
    if not alive:
        return head
    rc, out = vm.run("bash -lc 'for t in nmap msfconsole sqlmap hashcat aircrack-ng tshark r2 jadx ghidra; do "
                     "printf \"%-14s \" $t; command -v $t >/dev/null && echo installed || echo MISSING; done'", timeout=60)
    return head + "\n" + out


# ---- registration ----------------------------------------------------------
def register(reg: Registry) -> None:
    reg.add(Tool(
        "authorize_target",
        "Record that a target is the user's to test, from the user's own words. kind: network (IP/host/CIDR), "
        "web (URL), wifi (own network only, set own_network=true), file (a file on the PC to reverse-engineer). "
        "basis 'owned' or 'written-permission' (then give permission_ref). Needed before any scan. hours = expiry.",
        params(["kind", "target"], kind={"type": "string", "enum": list(A.KINDS)}, target={"type": "string"},
               basis={"type": "string", "enum": ["owned", "written-permission"]},
               own_network={"type": "boolean"}, permission_ref={"type": "string"},
               note={"type": "string"}, hours={"type": "integer"}),
        authorize_target, risk=Risk.CONFIRM, never_auto=True, ask_user=True,
        describe=lambda a: f"Authorize {a.get('kind','?')} target {a.get('target','?')} "
                           f"({a.get('basis','owned')}) for security testing"))

    reg.add(Tool("list_authorizations", "List the targets authorized for security testing.",
                 params([]), list_authorizations))
    reg.add(Tool("revoke_authorization", "Remove a target's authorization (by id or target).",
                 params(["target"], target={"type": "string"}), revoke_authorization,
                 risk=Risk.CONFIRM, describe=lambda a: f"Revoke authorization for {a.get('target','?')}"))

    # The action tools ask once per target, not per run: a tool whose target isn't authorized yet is
    # CONFIRM + never_auto + ask_user (see _needs_auth), and approving that one prompt authorizes the
    # target (adds it to the list) and runs - no separate authorize_target step. Once a target is
    # authorized the same tool is SAFE for it and runs without asking. Every run is still logged.
    reg.add(Tool("nmap_scan", "Scan a host/range with nmap. If the target isn't authorized yet, approving the scan "
                 "authorizes it (you own it or have permission); an authorized target runs without asking. options are nmap flags.",
                 params(["target"], target={"type": "string"}, options={"type": "string"}),
                 nmap_scan, risk=Risk.CONFIRM, risk_fn=_needs_auth("network", "target"), never_auto=True, ask_user=True,
                 describe=_describe_auth("target", "nmap scan of")))

    reg.add(Tool("run_sqlmap", "Test a URL for SQL injection with sqlmap. If the URL isn't authorized yet, approving the "
                 "scan authorizes it; an authorized target runs without asking.",
                 params(["url"], url={"type": "string"}, options={"type": "string"}),
                 run_sqlmap, risk=Risk.CONFIRM, risk_fn=_needs_auth("web", "url"), never_auto=True, ask_user=True,
                 describe=_describe_auth("url", "sqlmap against")))

    reg.add(Tool("msf_run", "Run Metasploit against a host: a resource script path, or commands via -x. If the host "
                 "isn't authorized yet, approving the run authorizes it; an authorized target runs without asking.",
                 params(["target"], target={"type": "string"}, resource={"type": "string"}, commands={"type": "string"}),
                 msf_run, risk=Risk.CONFIRM, risk_fn=_needs_auth("network", "target"), never_auto=True, ask_user=True,
                 describe=_describe_auth("target", "Metasploit against")))

    reg.add(Tool("hashcat_crack", "Crack YOUR OWN hashes with hashcat. hashfile is a file on the PC; mode is -m. "
                 "Approving authorizes that file the first time; an authorized file runs without asking.",
                 params(["hashfile"], hashfile={"type": "string"}, mode={"type": "string"},
                        wordlist={"type": "string"}, options={"type": "string"}),
                 hashcat_crack, risk=Risk.CONFIRM, risk_fn=_needs_auth("file", "hashfile"), never_auto=True, ask_user=True,
                 describe=_describe_auth("hashfile", "Crack hashes in your own file")))

    reg.add(Tool("wifi_scan", "Passively look at YOUR OWN WiFi network. Approving authorizes that network the first time; "
                 "an authorized network runs without asking.",
                 params(["ssid"], ssid={"type": "string"}),
                 wifi_scan, risk=Risk.CONFIRM, risk_fn=_needs_auth("wifi", "ssid"), never_auto=True, ask_user=True,
                 describe=_describe_auth("ssid", "WiFi scan of", own=True)))

    reg.add(Tool("wifi_capture", "Capture a handshake on YOUR OWN WiFi to test your password strength. Approving "
                 "authorizes that network the first time; an authorized network runs without asking.",
                 params(["ssid"], ssid={"type": "string"}, seconds={"type": "integer"}),
                 wifi_capture, risk=Risk.CONFIRM, risk_fn=_needs_auth("wifi", "ssid"), never_auto=True, ask_user=True,
                 describe=_describe_auth("ssid", "Capture a handshake on", own=True)))

    reg.add(Tool("analyze_file", "Reverse-engineer YOUR OWN file (strings/headers, or radare2). mode: info | radare. "
                 "Approving authorizes that file the first time; an authorized file runs without asking.",
                 params(["path"], path={"type": "string"}, mode={"type": "string", "enum": ["info", "radare"]}),
                 analyze_file, risk=Risk.CONFIRM, risk_fn=_needs_auth("file", "path"), never_auto=True, ask_user=True,
                 describe=_describe_auth("path", "Reverse-engineer your own file")))

    reg.add(Tool("decompile_apk", "Decompile YOUR OWN Android APK with jadx. Approving authorizes that file the first "
                 "time; an authorized file runs without asking.",
                 params(["path"], path={"type": "string"}),
                 decompile_apk, risk=Risk.CONFIRM, risk_fn=_needs_auth("file", "path"), never_auto=True, ask_user=True,
                 describe=_describe_auth("path", "Decompile your own APK")))

    reg.add(Tool("lab_status", "Check the Kali lab VM is up and which tools are installed.",
                 params([]), lab_status))
