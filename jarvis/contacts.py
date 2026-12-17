"""Your contacts: names with email addresses and phone numbers, kept in <data>/contacts.json.

They do two jobs:
- "Email Petar the offer" works without spelling out the address.
- They decide who JARVIS may write to without asking. An email, WhatsApp message or call goes
  out on your word when the address or number is in your own message, or belongs to a contact
  you named. Anyone else (an address found in a web page or in someone's email) is shown to you
  first. A contact is saved without asking only when its address or number came from your own
  words, so a web page can't slip in a "Petar" with a stranger's address.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from .tools.registry import Registry, Risk, Tool, ToolContext, params

_LOCK = threading.Lock()
LIMIT = 2000

_BG = dict(zip("абвгдежзийклмнопрстуфхцчшщъьюя",
               ["a", "b", "v", "g", "d", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t",
                "u", "f", "h", "ts", "ch", "sh", "sht", "a", "y", "yu", "ya"]))


def latin(text: str) -> str:
    """Bulgarian letters written the official Latin way, so "Петър" and "Petar" match."""
    return "".join(_BG.get(c, c) for c in str(text).lower())


def words(text: str) -> set[str]:
    raw = re.findall(r"[^\W_]+", str(text).lower())
    return set(raw) | {latin(w) for w in raw}


def digits(phone: str) -> str:
    return re.sub(r"\D", "", str(phone))


def norm_phone(phone: str, country: str = "359") -> str:
    """+359 88 123 4567, 0888 123 456 and 00359... all become +359881234567 (country from config)."""
    raw = str(phone).strip()
    d = digits(raw)
    if not d:
        return ""
    if raw.startswith("+"):
        return "+" + d
    if d.startswith("00"):
        return "+" + d[2:]
    if d.startswith("0") and country:
        return "+" + country + d[1:]
    return ("+" + d) if len(d) > 10 else d


def norm_email(addr: str) -> str:
    return str(addr).strip().strip("<>").lower()


class Contacts:
    def __init__(self, path: Path, country: str = "359") -> None:
        self.path = Path(path)
        self.country = country

    def items(self) -> list[dict[str, Any]]:
        with _LOCK:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                return data if isinstance(data, list) else []
            except (OSError, ValueError):
                return []

    def _save(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def find(self, query: str = "") -> list[dict[str, Any]]:
        q = str(query).strip().lower()
        items = self.items()
        if not q:
            return items
        qd, qw = digits(q), {latin(w) for w in re.findall(r"[^\W_]+", q)}
        out = []
        for c in items:
            hay = {latin(w) for w in re.findall(r"[^\W_]+", f"{c.get('name', '')} {c.get('note', '')}".lower())}
            if (q in str(c.get("email", "")).lower() or (len(qd) >= 5 and qd[-9:] in digits(c.get("phone", "")))
                    or (qw and all(any(h.startswith(w) for h in hay) for w in qw))):
                out.append(c)
        return out

    def add(self, name: str, email: str = "", phone: str = "", note: str = "") -> dict[str, Any]:
        name = " ".join(str(name).split())[:80]
        entry = {"name": name, "email": norm_email(email) if email else "",
                 "phone": norm_phone(phone, self.country) if phone else "", "note": str(note).strip()[:200],
                 "made": time.time()}
        items = self.items()
        with _LOCK:
            for c in items:  # same name: fill in what's new, keep the rest
                if c.get("name", "").lower() == name.lower():
                    for k in ("email", "phone", "note"):
                        if entry[k]:
                            c[k] = entry[k]
                    self._save(items)
                    return c
            items.append(entry)
            self._save(items[-LIMIT:])
        return entry

    def remove(self, name: str) -> dict[str, Any] | None:
        items = self.items()
        with _LOCK:
            for i, c in enumerate(items):
                if c.get("name", "").lower() == str(name).strip().lower():
                    gone = items.pop(i)
                    self._save(items)
                    return gone
        return None

    # ---- who may JARVIS write to without asking ------------------------------------------------
    def named(self, request: str) -> list[dict[str, Any]]:
        """Contacts whose name the user used in this request ("email Petar", "обади се на Мария")."""
        said = words(request)
        out = []
        for c in self.items():
            parts = [w for w in words(c.get("name", "")) if len(w) >= 3]
            if parts and any(p in said for p in parts):
                out.append(c)
        return out

    def email_ok(self, addr: str, request: str) -> bool:
        a = norm_email(addr)
        if not a:
            return False
        if a in str(request).lower():
            return True
        return any(c.get("email") == a for c in self.named(request))

    def phone_said(self, phone: str, request: str) -> bool:
        """The number itself is in the user's words (any spacing, with or without the country code)."""
        d = digits(norm_phone(phone, self.country))
        if len(d) < 6:
            return False
        for m in re.findall(r"\+?\d[\d\s\-().]{4,}\d", str(request)):
            said = digits(norm_phone(m, self.country))
            if len(said) >= 6 and (said.endswith(d[-9:]) or d.endswith(said[-9:])):
                return True
        return False

    def phone_ok(self, phone: str, request: str) -> bool:
        if self.phone_said(phone, request):
            return True
        d = digits(norm_phone(phone, self.country))
        return len(d) >= 6 and any(digits(c.get("phone", ""))[-9:] == d[-9:] for c in self.named(request) if c.get("phone"))


def book(ctx_or_dir, cfg: dict | None = None) -> Contacts:
    folder = getattr(ctx_or_dir, "data_dir", ctx_or_dir)
    cfg = cfg if cfg is not None else (getattr(ctx_or_dir, "cfg", None) or {})
    country = str(((cfg or {}).get("messages") or {}).get("country_code", "359") or "")
    return Contacts(Path(folder) / "contacts.json", country)


def _line(c: dict[str, Any]) -> str:
    bits = [c.get("email", ""), c.get("phone", "")]
    tail = ", ".join(b for b in bits if b)
    return f"{c['name']}: {tail or 'no address yet'}" + (f" ({c['note']})" if c.get("note") else "")


def _risk(args: dict, ctx: ToolContext) -> Risk:
    action = args.get("action", "find")
    if action == "remove":
        return Risk.CONFIRM
    if action == "add":
        req = getattr(ctx, "request", "") or ""
        email, phone = str(args.get("email", "")), str(args.get("phone", ""))
        cb = book(ctx)
        ok_mail = not email or norm_email(email) in req.lower()
        ok_phone = not phone or cb.phone_said(phone, req)
        return Risk.SAFE if ok_mail and ok_phone else Risk.CONFIRM
    return Risk.SAFE


def contacts(ctx: ToolContext, action: str = "find", name: str = "", email: str = "", phone: str = "",
             note: str = "", query: str = "") -> str:
    cb = book(ctx)
    if action == "add":
        if not name.strip() or not (email.strip() or phone.strip() or note.strip()):
            return "ERROR: give the contact's name and an email, a phone number or a note."
        if email and not re.fullmatch(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+", norm_email(email)):
            return f"ERROR: {email} isn't an email address."
        c = cb.add(name, email, phone, note)
        return "Saved: " + _line(c)
    if action == "remove":
        gone = cb.remove(name)
        return f"Removed {gone['name']} from your contacts." if gone else f"There's no contact called {name}."
    found = cb.find(query or name)
    if not found:
        return ("No contacts yet." if not cb.items() else f"No contact matches '{query or name}'.")
    more = f"\n(and {len(found) - 40} more)" if len(found) > 40 else ""
    return "\n".join(_line(c) for c in found[:40]) + more


def register(reg: Registry) -> None:
    reg.add(Tool(
        "contacts",
        "The user's contacts (names with email and phone). find: look someone up before emailing, messaging "
        "or calling them by name. add: save or update a contact when the user gives you their address or "
        "number. remove: delete one (asks first).",
        params([], action={"type": "string", "enum": ["find", "add", "remove"]}, name={"type": "string"},
               email={"type": "string"}, phone={"type": "string"}, note={"type": "string"},
               query={"type": "string", "description": "a name, part of an address or a number"}),
        contacts, risk_fn=_risk,
        describe=lambda a: {"add": f"Save the contact {a.get('name', '')}: {a.get('email', '')} {a.get('phone', '')}".strip(),
                            "remove": f"Delete the contact {a.get('name', '')}"}.get(a.get("action", ""),
                                                                                    f"Look up contacts: {a.get('query') or a.get('name') or 'all'}")))
