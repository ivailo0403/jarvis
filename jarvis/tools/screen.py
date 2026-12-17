"""What the last desktop Snapshot showed (Windows-MCP plug-in), so a click on a pay button in a
desktop app or shop asks first, like the browser's pay buttons do.

The desktop plug-in's Snapshot lists the window's controls as lines like
    [#13] (866,240) button "Buy now"  [action: click]
A later click by label (#13) or by position (near 866,240, also with mouse_click) is matched to
that control; if its name says buy/pay/order, the guard asks before the click, whatever the
auto-approve settings say.
"""

from __future__ import annotations

import re
import threading
import time

PAY = re.compile(
    r"\b(buy|pay|purchase|place (your )?order|order now|confirm order|complete order)\b"
    r"|\b(купи|плати|плащане|поръчай|завърши поръчката)\b", re.I)
LINE = re.compile(r"\[#(\d+)\]\s*\((-?\d+)\s*,\s*(-?\d+)\)\s*([^\"\[]*?)\s*\"((?:[^\"\\]|\\.)*)\"")
MAX_AGE = 600.0  # a Snapshot older than this says little about what is on screen now
RADIUS = 40  # pixels between a click and a control's centre to count as that control

_lock = threading.Lock()
_items: list[dict] = []
_at = 0.0


def remember(text: str) -> int:
    """Keep the controls of a Snapshot's answer. Returns how many were found."""
    global _items, _at
    found = [{"label": int(m.group(1)), "x": int(m.group(2)), "y": int(m.group(3)),
              "role": m.group(4).strip(), "name": m.group(5).replace('\\"', '"')} for m in LINE.finditer(text or "")]
    if found:
        with _lock:
            _items, _at = found, time.time()
    return len(found)


def _fresh() -> list[dict]:
    with _lock:
        return list(_items) if time.time() - _at < MAX_AGE else []


def by_label(label) -> dict | None:
    try:
        n = int(str(label).lstrip("#"))
    except (TypeError, ValueError):
        return None
    return next((i for i in _fresh() if i["label"] == n), None)


def at(x, y) -> dict | None:
    try:
        x, y = int(x), int(y)
    except (TypeError, ValueError):
        return None
    near = [(abs(i["x"] - x) + abs(i["y"] - y), i) for i in _fresh()]
    near = [(d, i) for d, i in near if d <= RADIUS * 1.5]
    return min(near, key=lambda di: di[0])[1] if near else None


def pay_target(tool: str, args: dict) -> str | None:
    """The name of the pay/buy/order control this click would press, or None."""
    item = None
    if tool.endswith("__Click"):
        item = by_label(args.get("label")) if args.get("label") not in (None, "") else None
        loc = args.get("loc")
        if item is None and isinstance(loc, (list, tuple)) and len(loc) == 2:
            item = at(*loc)
    elif tool == "mouse_click":
        item = at(args.get("x"), args.get("y"))
    if item and PAY.search(item["name"]):
        return item["name"]
    return None


def forget() -> None:
    global _items, _at
    with _lock:
        _items, _at = [], 0.0
