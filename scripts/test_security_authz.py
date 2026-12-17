"""Tests for the security-lab authorization gate (jarvis/security/authz.py).

Run:  python -I scripts/test_security_authz.py
No network, no VM, no side effects outside a temp folder.
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis.security.authz import Authz, AuthzDenied  # noqa: E402
from jarvis.tools import security as S  # noqa: E402
from jarvis.tools.registry import Registry, Risk  # noqa: E402

PASS = FAIL = 0


class _Ctx:
    """Minimal ToolContext stand-in for exercising the tool wrappers."""

    def __init__(self, data_dir, request=""):
        self.data_dir = Path(data_dir)
        self.request = request
        self.cfg = {}

    def resolve(self, p):
        return Path(p)

    def inside_roots(self, p):
        return True


class _FakeVM:
    """Stands in for the Kali VM. iface_out is what `iw dev` reports (empty = no monitor-mode adapter)."""

    def __init__(self, iface_out=""):
        self.host, self.port, self.user = "127.0.0.1", 2222, "jarvis"
        self._iface = iface_out

    def run(self, argv, timeout=None):
        cmd = argv if isinstance(argv, str) else " ".join(map(str, argv))
        if "iw dev" in cmd:
            return 0, self._iface
        return 0, "CH 6  BSSID  PWR  (fake airodump output)"

    def put(self, local, name=None):
        return "/home/jarvis/work/x"

    def alive(self):
        return True


def ok(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}")


def denies(name, fn):
    try:
        fn()
        ok(name, False)
    except AuthzDenied:
        ok(name, True)


def raises_value(name, fn):
    try:
        fn()
        ok(name, False)
    except ValueError:
        ok(name, True)


def main():
    d = Path(tempfile.mkdtemp(prefix="authz-test-"))
    box = Authz(d)

    print("no grant -> every target denied")
    denies("nmap on unauthorized host", lambda: box.check("network", "192.168.1.5", tool="nmap"))
    denies("sqlmap on unauthorized url", lambda: box.check("web", "http://example.com", tool="sqlmap"))

    print("grant a private host, then it is allowed and neighbours are not")
    box.grant("network", "192.168.56.0/24", "owned", by="Ivaylo", evidence="scan my lab network")
    ok("host inside granted /24 allowed", box.check("network", "192.168.56.101", tool="nmap").target == "192.168.56.0/24")
    ok("the whole /24 allowed", box.find("network", "192.168.56.0/24") is not None)
    denies("a host outside the /24 denied", lambda: box.check("network", "192.168.57.1", tool="nmap"))
    denies("a public host still denied", lambda: box.check("network", "8.8.8.8", tool="nmap"))

    print("public target needs written permission, and broad public ranges are refused")
    raises_value("public host without written permission refused",
                 lambda: box.grant("network", "93.184.216.34", "owned"))
    raises_value("broad public range refused even with permission",
                 lambda: box.grant("network", "93.184.0.0/16", "written-permission", permission_ref="letter.pdf"))
    raises_value("written permission needs a reference",
                 lambda: box.grant("network", "93.184.216.34", "written-permission"))
    g = box.grant("network", "93.184.216.34", "written-permission", permission_ref="client-RoE-2026.pdf",
                  evidence="test the server I was hired to test, 93.184.216.34")
    ok("authorized public host now allowed", box.check("network", "93.184.216.34").id == g.id)

    print("wifi must be marked own-network")
    raises_value("wifi grant without own_network refused", lambda: box.grant("wifi", "MyHomeNet", "owned"))
    box.grant("wifi", "MyHomeNet", "owned", own_network=True, evidence="test my own wifi MyHomeNet")
    ok("own wifi allowed", box.check("wifi", "MyHomeNet").own_network is True)
    denies("a different wifi denied", lambda: box.check("wifi", "NeighbourNet"))

    print("file targets: existence and ownership are enforced by the caller's facts")
    box.grant("file", "C:/Users/User/Desktop/app.apk", "owned", evidence="reverse engineer my own app.apk")
    denies("file that does not exist denied",
           lambda: box.check("file", "C:/Users/User/Desktop/app.apk", file_exists=False))
    denies("file outside allowed folders denied",
           lambda: box.check("file", "C:/Users/User/Desktop/app.apk", file_exists=True, inside_roots=False))
    ok("own existing file allowed",
       box.check("file", "C:/Users/User/Desktop/app.apk", file_exists=True, inside_roots=True) is not None)

    print("expiry works")
    box.grant("network", "10.0.0.5", "owned", expires=time.time() - 1, evidence="old grant for 10.0.0.5")
    denies("expired grant denied", lambda: box.check("network", "10.0.0.5"))

    print("revoke works")
    box.grant("network", "10.1.1.0/24", "owned", evidence="my lab 10.1.1.0/24")
    ok("allowed before revoke", box.find("network", "10.1.1.9") is not None)
    box.revoke("10.1.1.0/24")
    denies("denied after revoke", lambda: box.check("network", "10.1.1.9"))

    print("everything is logged (allowed and denied)")
    audit = (d / "security" / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    ok("audit log has grant entries", any('"event": "grant"' in ln for ln in audit))
    ok("audit log has denied entries", any('"event": "denied"' in ln for ln in audit))
    ok("audit log has allowed entries", any('"event": "allowed"' in ln for ln in audit))

    print("tool wrappers: one approval per target; authorizing is the only prompt")
    reg = Registry()
    S.register(reg)
    ok("authorize_target still asks and can never be auto-approved",
       reg.get("authorize_target").risk == Risk.CONFIRM and reg.get("authorize_target").never_auto)
    ok("revoke_authorization still asks", reg.get("revoke_authorization").risk == Risk.CONFIRM)
    for name in ("nmap_scan", "run_sqlmap", "msf_run", "hashcat_crack", "wifi_scan",
                 "wifi_capture", "analyze_file", "decompile_apk"):
        ok(f"{name} runs without a per-run prompt (SAFE)", reg.get(name).risk == Risk.SAFE)

    # The user approves the Allow card; their click (or a short "yes") doesn't repeat the target.
    # authorize_target must accept that - the guard's confirmation is the gate, not a word-match.
    res = S.authorize_target(_Ctx(d, request="yes"), "network", "192.168.123.0/24", basis="owned")
    ok("authorize_target accepts an Allow-click approval (no word-match refusal)",
       res.startswith("Authorized") and "ERROR" not in res)
    ok("the grant it created is usable by the gate", box.find("network", "192.168.123.45") is not None)

    print("wifi tools give the honest hardware reason, never a made-up Windows workaround")
    S.authorize_target(_Ctx(d, request="test my own wifi LabNet"), "wifi", "LabNet",
                       basis="owned", own_network=True)
    _real_vm = S._vm
    try:
        S._vm = lambda ctx: _FakeVM(iface_out="")          # VM has no wireless interface
        msg = S.wifi_scan(_Ctx(d), "LabNet")
        ok("wifi_scan explains the adapter requirement",
           "monitor mode" in msg and "USB WiFi adapter" in msg and "AR9271" in msg)
        ok("wifi_capture gives the same honest message", "monitor mode" in S.wifi_capture(_Ctx(d), "LabNet"))
        S._vm = lambda ctx: _FakeVM(iface_out="wlan0\n")   # an adapter is now present
        ok("wifi_scan runs on the adapter when one is present",
           "monitor mode" not in S.wifi_scan(_Ctx(d), "LabNet"))
    finally:
        S._vm = _real_vm

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
