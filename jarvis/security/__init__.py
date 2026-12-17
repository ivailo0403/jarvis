"""The security lab: the ethical-hacking module.

Everything here runs inside a Kali Linux virtual machine (see scripts/security_lab),
so nothing touches the Windows host or JARVIS's own program. One rule stands in front
of every scan, attack or crack: the authorization gate (authz.py). No target is ever
touched unless you have told JARVIS, in your own words, that it is yours or that you
hold written permission to test it, and every attempt is written to an append-only log.

Out of scope for good (they act on other people or the airwaves, so no "own use" exists):
RF jammers, tracking or profiling people (people-OSINT), remote-access trojans, and
keystroke or screen eavesdropping (TEMPEST). The module never builds or runs these.
"""

from .authz import Authz, AuthzDenied, require

__all__ = ["Authz", "AuthzDenied", "require"]
