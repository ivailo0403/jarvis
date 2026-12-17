"""Hide secrets before anything is written down (diary, saved skills, action log).

Catches API keys and tokens, values after words like "password" or "code", card numbers (Luhn
check), IBANs and Bulgarian personal numbers (EGN, with their check digit). Ordinary text,
addresses and phone numbers are left alone.
"""

from __future__ import annotations

import re

HIDDEN = "[hidden]"

TOKENS = re.compile(
    r"\bsk-[A-Za-z0-9_\-]{16,}"                     # Anthropic / OpenAI style keys
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}"                 # GitHub tokens
    r"|\bxox[abpr]-[A-Za-z0-9-]{10,}"                # Slack tokens
    r"|\bAKIA[0-9A-Z]{16}\b"                         # AWS access key ids
    r"|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}"         # JWTs
    r"|\bBearer\s+[A-Za-z0-9._\-+/=]{16,}", re.I)
NAMED = re.compile(
    r"(?P<k>\b(?:password|passwd|passcode|pwd|pin|otp|one[- ]time code|verification code|security code|code|"
    r"token|secret|api[ _-]?key|cvv|cvc|парола|пин|код)\b[\"']?\s*(?:is|=|:|е)?\s*[\"']?)"
    r"(?P<v>[^\s\"',;]{3,})", re.I)
CARD = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,4})?\b")
TEN = re.compile(r"(?<![\d.])\d{10}(?![\d.])")


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def _egn(n: str) -> bool:
    """A valid Bulgarian personal number: a real birth date and the right check digit."""
    month = int(n[2:4])
    if not (1 <= month <= 12 or 21 <= month <= 32 or 41 <= month <= 52) or not 1 <= int(n[4:6]) <= 31:
        return False
    check = sum(int(d) * w for d, w in zip(n, (2, 4, 8, 5, 10, 9, 7, 3, 6))) % 11
    return (0 if check == 10 else check) == int(n[9])


STAMP = re.compile(r"(?:19|20)\d\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[-_ T]?(?:[01]\d|2[0-3])[0-5]\d[0-5]\d")


def _card(m: re.Match) -> str:
    if STAMP.fullmatch(m.group(0)):  # a date and time in a file name (20261217-034606), not a card
        return m.group(0)
    digits = re.sub(r"\D", "", m.group(0))
    return HIDDEN if 13 <= len(digits) <= 19 and _luhn(digits) else m.group(0)


def _named(m: re.Match) -> str:
    # "pin the tab", "password manager": a word after the name is hidden only when it is set apart
    # ("password: x", "code is x", "pin = x") or looks like a code (has a digit).
    said = re.search(r"(\bis\b|=|:|\bе\b)", m.group("k")[len(m.group("k").split()[0]):] if m.group("k").split() else "")
    if not said and not re.search(r"\d", m.group("v")):
        return m.group(0)
    return m.group("k") + HIDDEN


def redact(text: str) -> str:
    if not text:
        return text
    text = TOKENS.sub(HIDDEN, text)
    text = NAMED.sub(_named, text)
    text = IBAN.sub(HIDDEN, text)
    text = CARD.sub(_card, text)
    text = TEN.sub(lambda m: HIDDEN if _egn(m.group(0)) else m.group(0), text)
    return text


def redact_obj(obj):
    """Redact every string inside a JSON-like value."""
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v) for v in obj]
    return obj
