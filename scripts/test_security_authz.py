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

PASS = FAIL = 0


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

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
