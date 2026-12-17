"""Which tools the local brain is shown for one request.

Every tool's name, description and parameters go into the prompt. With all modules and plug-ins on
(mail, phone, business, the security lab, Concat's 50 video tools...) that grew past 130 tools and
about 45,000 tokens, while the local model holds 16,384 in all: llama.cpp refused the request.

So the local brain gets a steady base (the core: files, programs, keys and mouse, the browser,
memory, reminders, then JARVIS's other tools in order, the same every time so the model server can
reuse what it already read) and after it the tools whose words match the request, up to a budget. Plug-in tools (names with "__")
only come when they match. Tools used for the previous question stay, so "now send it" still finds
the mail tool. If the model needs something it wasn't shown, more_tools finds and adds it.
Claude has a far bigger window and always gets everything.
"""

from __future__ import annotations

import json
import math
import re
from typing import Iterable

from .brain.base import ToolSpec

CHARS_PER_TOKEN = 3.3  # tool schemas are JSON: shorter tokens than plain English
SHARE = 0.45  # of the model's window, for the tool list; the rest is instructions, talk and the answer

CORE = (
    "get_time", "system_status", "remember", "recall",
    "list_dir", "read_file", "search_files", "write_file", "make_dir", "move_path", "delete_path",
    "open_app", "list_running", "close_app", "focus_window", "run_shell",
    "type_text", "press_keys", "mouse_click", "screenshot",
    "browser_open", "browser_read", "browser_click", "browser_type", "browser_keys", "browser_find",
    "browser_look", "browser_back", "browser_scroll",
    "calculate", "remind_me", "set_timer", "reminders", "read_diary", "more_tools",
)

# Words people say that tool descriptions don't: each adds the words the tools do use.
ALSO = {
    "email": "mail", "emails": "mail", "inbox": "mail", "gmail": "mail",
    "text": "message whatsapp", "texts": "message whatsapp", "msg": "message whatsapp", "viber": "message",
    "ring": "call phone", "dial": "call phone", "phone": "call", "calls": "call",
    "photo": "picture image", "image": "picture", "draw": "picture", "wallpaper": "picture",
    "website": "browser web page", "site": "browser web page", "google": "browser web search",
    "youtube": "browser video", "internet": "browser web", "online": "web browser",
    "alarm": "remind timer", "wake": "remind timer",
    "sales": "shop orders", "sold": "shop orders", "revenue": "shop sales", "invoice": "invoices business",
    "customers": "customer business", "crm": "business customer", "newsletter": "listmonk mail",
    "hack": "security lab", "hacking": "security lab", "pentest": "security lab", "kali": "security lab",
    "scan": "security lab nmap", "crack": "hashcat security", "wifi": "security lab",
    "cost": "usage claude", "spend": "usage cost", "tokens": "usage",
    "3d": "blender freecad model", "cad": "freecad", "render": "blender",
    "edit": "video cut", "clip": "video", "film": "video", "movie": "video", "mp3": "video audio",
    "doc": "document", "docs": "document", "pdf": "document",
    "price": "materials offer store", "quote": "offer", "paint": "materials picture",
    "forecast": "weather", "rain": "weather", "news": "briefing",
}

STOP = set("the a an and or to of in on at for with from by is are be it this that these those my me i you your "
           "please can could would will do does did just now then so up out as if not no yes what which who how "
           "when where there here get make some any all".split())


def _stem(w: str) -> str:
    for end in ("ing", "ed", "es", "s"):
        if len(w) > len(end) + 3 and w.endswith(end):
            return w[: -len(end)]
    return w


def words(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if w in STOP or len(w) < 2:
            continue
        out.append(_stem(w))
        out += [_stem(x) for x in ALSO.get(w, "").split()]
    return out


def size(spec: ToolSpec) -> int:
    return len(json.dumps({"name": spec.name, "description": spec.description, "parameters": spec.parameters}))


def plugin(spec: ToolSpec) -> bool:
    return "__" in spec.name


def _bags(specs: list[ToolSpec]) -> list[dict[str, float]]:
    bags = []
    for s in specs:
        bag: dict[str, float] = {}
        for w in words(s.name.replace("__", " ").replace("_", " ")):
            bag[w] = bag.get(w, 0) + 3.0  # the name says most
        for w in words(s.description):
            bag[w] = bag.get(w, 0) + 1.0
        bags.append(bag)
    return bags


def scores(specs: list[ToolSpec], text: str, earlier: str = "") -> list[float]:
    """How well each tool matches the request (and, at half weight, the question before it)."""
    bags = _bags(specs)
    n = len(specs) or 1
    df: dict[str, int] = {}
    for bag in bags:
        for w in bag:
            df[w] = df.get(w, 0) + 1
    want: dict[str, float] = {}
    for w in words(text):
        want[w] = 1.0
    for w in words(earlier):
        want.setdefault(w, 0.5)
    out = []
    for bag in bags:
        sc = 0.0
        for w, weight in want.items():
            if w in bag:
                sc += weight * min(bag[w], 4.0) * math.log(1 + n / df[w])
        out.append(sc)
    return out


BASE = 0.7  # of the budget: the same tools every time, so the model server reuses what it read


def base(specs: list[ToolSpec], budget: int) -> list[int]:
    """The part of the list that never changes between requests: the core, then JARVIS's own tools in
    registry order, within BASE of the budget. The warm-up reads exactly this."""
    sizes = [size(s) for s in specs]
    room = int(budget * BASE)
    chosen, used = [], 0
    for i, s in enumerate(specs):
        if s.name in CORE:
            chosen.append(i)
            used += sizes[i]
    for i, s in enumerate(specs):
        if i not in chosen and not plugin(s) and used + sizes[i] <= room:
            chosen.append(i)
            used += sizes[i]
    return sorted(chosen)


def pick(specs: list[ToolSpec], text: str, budget: int, keep: Iterable[str] = (), earlier: str = "") -> list[ToolSpec]:
    """The tools to show for this request, within about `budget` characters.

    First the steady base (same every time), then what this request needs (the last question's tools,
    then the best matches): the chat template writes the tool list before the conversation, so a
    steady start lets llama-server reuse it and read only the request's own tools again."""
    sizes = [size(s) for s in specs]
    if sum(sizes) <= budget:
        return list(specs)
    fixed = base(specs, budget)
    have = set(fixed)
    used = sum(sizes[i] for i in fixed)
    keep = set(keep)
    sc = scores(specs, text, earlier)
    want = [i for i, s in enumerate(specs) if s.name in keep and i not in have]
    want += sorted((i for i in range(len(specs)) if sc[i] > 0 and i not in have and specs[i].name not in keep),
                   key=lambda i: -sc[i])
    extra = []
    for i in want:
        if used + sizes[i] <= budget:
            extra.append(i)
            used += sizes[i]
    return [specs[i] for i in fixed] + [specs[i] for i in sorted(extra)]


def budget_for(context_tokens: int, share: float = SHARE) -> int:
    return int(max(context_tokens, 2048) * share * CHARS_PER_TOKEN)


def find(specs: list[ToolSpec], what: str, shown: Iterable[str] = (), limit: int = 8) -> list[ToolSpec]:
    """For more_tools: the best matches the model hasn't been shown yet."""
    shown = set(shown)
    sc = scores(specs, what)
    best = sorted((i for i in range(len(specs)) if sc[i] > 0 and specs[i].name not in shown), key=lambda i: -sc[i])
    return [specs[i] for i in best[:limit]]
