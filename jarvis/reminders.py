"""Reminders and timers: "remind me at 18:30 to call the bank", "set a timer for 10 minutes".

They are kept in <data>/reminders.json, so they survive a restart. While the dashboard runs, a
clock checks every few seconds; when one is due JARVIS says it (if speech is on), writes it in the
chat and shows a Windows notification. One that fell due while JARVIS was off is given at the next
start, marked late, if it is less than a day old. Repeating ones (daily, weekdays, weekly) move on
to their next time.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from .tools.registry import Registry, Tool, ToolContext, params

REPEATS = ("daily", "weekdays", "weekly")
LATE_LIMIT = 24 * 3600  # a reminder missed by more than this is dropped instead of given late
_LOCK = threading.Lock()  # the clock thread and the agent's tools share the file

DAYS = {d: i for i, d in enumerate(("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"))}
DAYS.update({d[:3]: i for d, i in list(DAYS.items())})
MONTHS = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"), 1)}
MONTHS.update({m[:3]: i for m, i in list(MONTHS.items())})
UNITS = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1, "m": 60, "min": 60, "mins": 60, "minute": 60,
         "minutes": 60, "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600, "d": 86400, "day": 86400,
         "days": 86400, "week": 604800, "weeks": 604800}
WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
         "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45, "sixty": 60}


class WhenError(ValueError):
    """The time couldn't be read; the message says how to give it."""


# ---- reading times ---------------------------------------------------------------
def _duration(text: str) -> float | None:
    """'10 minutes', '1h 30m', 'an hour and a half', '90 sec', 'half an hour' -> seconds."""
    t = text.lower().replace(",", " ").replace(" and a half", " +half").strip()
    if t in ("half an hour", "half hour"):
        return 1800.0
    total, found, last_unit = 0.0, False, 0
    for num, unit in re.findall(r"(\d+(?:\.\d+)?|[a-z\-]+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?|[smhd])\b", t):
        n = float(num) if num[0].isdigit() else WORDS.get(num)
        if n is None:
            continue
        total += n * UNITS[unit]
        found, last_unit = True, UNITS[unit]
    if not found:
        return None
    if "+half" in t:
        total += last_unit / 2
    rest = re.sub(r"(\d+(?:\.\d+)?|[a-z\-]+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?|[smhd])\b|\+half|\band\b|\bin\b|\bfor\b",
                  "", t).strip()
    return total if not rest and total > 0 else None


def _clock(text: str) -> tuple[int, int] | None:
    """'18:30', '6:30 pm', '6pm', '9', 'noon', 'midnight', '18.30' -> (hour, minute)."""
    t = text.strip().lower().replace(" ", "")
    if t in ("noon", "midday"):
        return 12, 0
    if t == "midnight":
        return 0, 0
    m = re.fullmatch(r"(\d{1,2})(?:[:.h](\d{2}))?(am|pm|a\.m\.|p\.m\.)?", t)
    if not m:
        return None
    h, mi, half = int(m[1]), int(m[2] or 0), (m[3] or "").replace(".", "")
    if half == "pm" and h < 12:
        h += 12
    elif half == "am" and h == 12:
        h = 0
    if h > 23 or mi > 59:
        return None
    return h, mi


def when(text: str, now: dt.datetime | None = None) -> dt.datetime:
    """Read a time the way people say it. A time of day that has passed means tomorrow."""
    now = (now or dt.datetime.now()).replace(microsecond=0)
    t = " ".join(str(text).lower().replace("o'clock", "").split())
    t = re.sub(r"^(on|at|by)\s+", "", t)
    if not t:
        raise WhenError("When? Say a time like 18:30, 'in 10 minutes' or 'tomorrow 9:00'.")
    if t.startswith("in "):
        d = _duration(t[3:])
        if d is None:
            raise WhenError(f"I can't read {text!r}. Say it like 'in 10 minutes' or 'in 2 hours'.")
        return now + dt.timedelta(seconds=d)
    d = _duration(t)
    if d is not None:  # a timer: "10 minutes"
        return now + dt.timedelta(seconds=d)
    if re.match(r"\d{4}-\d{2}-\d{2}", t):  # 2026-12-20, 2026-12-20 09:00, 2026-12-20T09:00
        try:
            at = dt.datetime.fromisoformat(t.replace(" at ", " ").upper().replace(" ", "T", 1)).replace(tzinfo=None)
        except ValueError:
            raise WhenError(f"{text!r} isn't a date and time I can read.") from None
        return at.replace(hour=9) if len(t) == 10 else at

    day: dt.date | None = None
    same_weekday = False
    rest = t
    m = re.match(r"(today|tonight|tomorrow|day after tomorrow)\b\s*(?:at\s+)?(.*)", t)
    if m:
        day = now.date() + dt.timedelta(days={"today": 0, "tonight": 0, "tomorrow": 1, "day after tomorrow": 2}[m[1]])
        rest = m[2] or ("20:00" if m[1] == "tonight" else "")
    m = m or re.match(r"(?:next\s+|this\s+)?([a-z]+)\b\s*(?:at\s+)?(.*)", t)
    if day is None and m and m[1] in DAYS:
        ahead = (DAYS[m[1]] - now.weekday()) % 7
        same_weekday = ahead == 0 and not t.startswith("next ")
        day = now.date() + dt.timedelta(days=ahead or 7)
        if same_weekday:
            day = now.date()
        rest = m[2]
    if day is None:  # 20.12, 20.12.2026, 20/12, december 20, 20 december
        m = re.match(r"(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b\s*(?:at\s+)?(.*)", t)
        if m:
            year = int(m[3]) + (2000 if m[3] and len(m[3]) == 2 else 0) if m[3] else now.year
            day, rest = _date(year, int(m[2]), int(m[1]), text), m[4]
        else:
            m = re.match(r"([a-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?\b\s*(?:at\s+)?(.*)", t) or None
            n = re.match(r"(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]+)\b\s*(?:at\s+)?(.*)", t) if not m else None
            if m and m[1] in MONTHS:
                day, rest = _date(now.year, MONTHS[m[1]], int(m[2]), text), m[3]
            elif n and n[2] in MONTHS:
                day, rest = _date(now.year, MONTHS[n[2]], int(n[1]), text), n[3]
        if day is not None and day < now.date() and not re.search(r"\d{4}|[./]\d{1,2}[./]\d", t):
            day = day.replace(year=day.year + 1)  # "20 March" in December means next year's
    hm = _clock(rest) if rest else None
    if day is None and hm is None:
        raise WhenError(f"I can't read {text!r}. Say a time like 18:30, 'in 10 minutes' or 'tomorrow 9:00'.")
    if rest and hm is None:
        raise WhenError(f"I can't read the time in {text!r}. Say it like 18:30 or 6:30 pm.")
    if day is None:
        if hm is None:
            raise WhenError(f"I can't read {text!r}. Say a time like 18:30, 'in 10 minutes' or 'tomorrow 9:00'.")
        at = now.replace(hour=hm[0], minute=hm[1], second=0)
        return at if at > now else at + dt.timedelta(days=1)
    h, mi = hm or (9, 0)  # a day without a time: nine in the morning
    at = dt.datetime.combine(day, dt.time(h, mi))
    return at + dt.timedelta(days=7) if same_weekday and at <= now else at  # "monday 9:00" said on a Monday at 10


def _date(year: int, month: int, d: int, text: str) -> dt.date:
    try:
        return dt.date(year, month, d)
    except ValueError:
        raise WhenError(f"{text!r} isn't a real date.") from None


def say_when(at: dt.datetime, now: dt.datetime | None = None, seconds: bool = True) -> str:
    """'18:30 today (in 2 h 5 min)', 'Friday 20 Dec at 09:00 (in 3 days)'."""
    now = now or dt.datetime.now()
    left = (at - now).total_seconds()
    if left < 3600:
        mins, secs = divmod(max(0, round(left)), 60)
        if mins >= 10 or (mins and not seconds):  # whole minutes, rounded: "in 20 min", not "in 19 min" a moment later
            mins, secs = round(left / 60), 0
        span = f"in {mins} min" + (f" {secs} s" if secs else "") if mins else f"in {secs} s"
    elif left < 2 * 86400:
        h, mins = divmod(round(left / 60), 60)
        span = f"in {h} h" + (f" {mins} min" if mins and h < 10 else "")
    else:
        span = f"in {round(left / 86400)} days"
    days = (at.date() - now.date()).days
    day = "today" if days == 0 else "tomorrow" if days == 1 else at.strftime("%A %d %b").replace(" 0", " ")
    return f"{at:%H:%M} {day} ({span})" if days < 2 else f"{day} at {at:%H:%M} ({span})"


def _next(at: dt.datetime, repeat: str) -> dt.datetime:
    if repeat == "weekly":
        return at + dt.timedelta(days=7)
    at += dt.timedelta(days=1)
    while repeat == "weekdays" and at.weekday() >= 5:
        at += dt.timedelta(days=1)
    return at


# ---- the list ----------------------------------------------------------------------
class Reminders:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _load(self) -> list[dict[str, Any]]:
        try:
            items = json.loads(self.path.read_text(encoding="utf-8"))
            return items if isinstance(items, list) else []
        except (OSError, ValueError):
            return []

    def _save(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(sorted(items, key=lambda r: r["at"]), indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def items(self) -> list[dict[str, Any]]:
        with _LOCK:
            return sorted(self._load(), key=lambda r: r["at"])

    def add(self, at: dt.datetime, text: str, repeat: str = "", timer: bool = False, kind: str = "") -> dict[str, Any]:
        item = {"id": uuid.uuid4().hex[:8], "at": at.timestamp(), "text": " ".join(str(text).split())[:300],
                "repeat": repeat if repeat in REPEATS else "", "timer": timer, "made": time.time()}
        if kind:
            item["kind"] = kind  # "briefing": the daily briefing is composed when it is due
        with _LOCK:
            items = self._load()
            items.append(item)
            self._save(items)
        return item

    def cancel(self, number: int) -> dict[str, Any] | None:
        with _LOCK:
            items = sorted(self._load(), key=lambda r: r["at"])
            if not 1 <= number <= len(items):
                return None
            gone = items.pop(number - 1)
            self._save(items)
            return gone

    def cancel_id(self, rid: str) -> dict[str, Any] | None:
        with _LOCK:
            items = self._load()
            gone = next((r for r in items if r.get("id") == rid), None)
            if gone:
                self._save([r for r in items if r is not gone])
            return gone

    def due(self, now: float | None = None) -> list[dict[str, Any]]:
        """Take out what is due (repeating ones move on). Each comes back with 'late' in seconds."""
        now = time.time() if now is None else now
        fired: list[dict[str, Any]] = []
        with _LOCK:
            items = self._load()
            keep = []
            for r in items:
                if r["at"] > now:
                    keep.append(r)
                    continue
                late = now - r["at"]
                if late <= LATE_LIMIT:
                    fired.append({**r, "late": late})
                if r.get("repeat"):
                    at = dt.datetime.fromtimestamp(r["at"])
                    while at.timestamp() <= now:
                        at = _next(at, r["repeat"])
                    keep.append({**r, "at": at.timestamp()})
            if fired or len(keep) != len(items) or any(a is not b for a, b in zip(keep, items)):
                self._save(keep)
        return fired


def store(ctx_or_dir) -> Reminders:
    folder = getattr(ctx_or_dir, "data_dir", ctx_or_dir)
    return Reminders(Path(folder) / "reminders.json")


# ---- tools --------------------------------------------------------------------------
def remind_me(ctx: ToolContext, when_: str = "", text: str = "", repeat: str = "", **kw) -> str:
    when_ = when_ or kw.get("when", "")
    if not str(text).strip():
        return "ERROR: what should I remind you about? Give text."
    try:
        at = when(when_)
    except WhenError as e:
        return f"ERROR: {e}"
    if at <= dt.datetime.now():
        return "ERROR: that time has already passed."
    r = store(ctx).add(at, text, repeat)
    again = f", then {r['repeat']}" if r["repeat"] else ""
    return f"Reminder set for {say_when(at)}{again}: {r['text']}"


def set_timer(ctx: ToolContext, duration: str, label: str = "") -> str:
    d = _duration(str(duration).removeprefix("in ").strip()) if duration else None
    if d is None:
        try:
            d = float(duration) * 60  # a bare number is minutes
        except (TypeError, ValueError):
            return "ERROR: how long? Say it like '10 minutes' or '1 hour 30 minutes'."
    if not 1 <= d <= 7 * 86400:
        return "ERROR: a timer runs from 1 second to 7 days."
    at = dt.datetime.now() + dt.timedelta(seconds=d)
    store(ctx).add(at, label or f"{_span(d)} timer", timer=True)
    return f"Timer set: {_span(d)}, ends at {at:%H:%M:%S}."


def _span(seconds: float) -> str:
    s = round(seconds)
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return " ".join(p for p in (f"{h} h" if h else "", f"{m} min" if m else "", f"{s} s" if s else "") if p) or "0 s"


def reminders(ctx: ToolContext, action: str = "list", number: int | None = None) -> str:
    box = store(ctx)
    if action == "cancel":
        if number is None:
            return "ERROR: which one? Give its number from the list."
        gone = box.cancel(int(number))
        return f"Cancelled: {gone['text']}" if gone else f"There is no reminder number {number}."
    items = box.items()
    if not items:
        return "No reminders or timers are set."
    return "\n".join(f"{n}. {say_when(dt.datetime.fromtimestamp(r['at']))}: {r['text']}"
                     + (f" (repeats {r['repeat']})" if r.get("repeat") else "") + (" [timer]" if r.get("timer") else "")
                     for n, r in enumerate(items, 1))


def register(reg: Registry) -> None:
    text = {"type": "string"}
    reg.add(Tool("remind_me", "Set a reminder. when: like '18:30', 'in 20 minutes', 'tomorrow 9:00', 'friday 17:00', "
                 "'20.12 10:00'. repeat: daily, weekdays or weekly (optional).",
                 params(["when", "text"], when={**text, "description": "when to remind"}, text={**text, "description": "what to say"},
                        repeat={"type": "string", "enum": list(REPEATS)}),
                 lambda ctx, when="", text="", repeat="": remind_me(ctx, when, text, repeat),
                 describe=lambda a: f"Reminder {a.get('when', '')}: {str(a.get('text', ''))[:60]}"))
    reg.add(Tool("set_timer", "Start a timer, like '10 minutes' or '1 hour 30 minutes'.",
                 params(["duration"], duration=text, label={**text, "description": "what it's for, optional"}),
                 set_timer, describe=lambda a: f"Timer {a.get('duration', '')}"))
    reg.add(Tool("reminders", "List the reminders and timers that are set, or cancel one by its number.",
                 params([], action={"type": "string", "enum": ["list", "cancel"]}, number={"type": "integer"}),
                 reminders, describe=lambda a: f"Reminders: {a.get('action', 'list')}"))


# ---- giving them ------------------------------------------------------------------------
def notify(title: str, text: str, silent: bool = False) -> None:
    """A Windows notification (toast), through Windows PowerShell's own WinRT access. The text goes
    in through environment variables, so nothing in it can act as a command. silent: no chime
    (used while JARVIS's voice replies are off)."""
    if os.name != "nt":
        return
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
        "$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        "$t = $x.GetElementsByTagName('text');"
        "$t.Item(0).AppendChild($x.CreateTextNode($env:JARVIS_TOAST_TITLE)) | Out-Null;"
        "$t.Item(1).AppendChild($x.CreateTextNode($env:JARVIS_TOAST_TEXT)) | Out-Null;"
        "if ($env:JARVIS_TOAST_SILENT -eq '1') { $a = $x.CreateElement('audio'); $a.SetAttribute('silent', 'true');"
        " $x.DocumentElement.AppendChild($a) | Out-Null };"
        "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))"
    )
    env = {**os.environ, "JARVIS_TOAST_TITLE": title[:60], "JARVIS_TOAST_TEXT": text[:200],
           "JARVIS_TOAST_SILENT": "1" if silent else "0"}
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=subprocess.CREATE_NO_WINDOW)
    except OSError:
        pass


def message(r: dict[str, Any], user: str = "") -> str:
    """What JARVIS says when one is due."""
    if r.get("timer"):
        said = f"Your {r['text']} is up." if r["text"].endswith(" timer") else f"Time's up: {r['text']}."
    else:
        said = f"A reminder: {r['text'].rstrip('.')}."
    if r.get("late", 0) > 120:
        said += f" (It was due at {dt.datetime.fromtimestamp(r['at']):%H:%M}, while I was off.)"
    return f"{user}, {said[0].lower()}{said[1:]}" if user else said


class Clock:
    """Checks the list every few seconds and hands each due reminder to `give`."""

    def __init__(self, box: Reminders, give: Callable[[dict[str, Any]], None], every: float = 5.0) -> None:
        self.box, self.give, self.every = box, give, every
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="jarvis-reminders", daemon=True)

    def start(self) -> "Clock":
        self.thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def tick(self) -> int:
        fired = self.box.due()
        for r in fired:
            try:
                self.give(r)
            except Exception:
                pass
        return len(fired)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self.every)
