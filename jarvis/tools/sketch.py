"""Whiteboard sketches with Excalidraw: diagrams, plans and doodles as .excalidraw files you can keep editing.

sketch: boxes, circles, lines, arrows and words (a simple list) become an Excalidraw file plus a hand-drawn
looking picture to check. Open the file in Excalidraw (the local one from Apps > Business apps, or
excalidraw.com: menu > Open) to move things around. Workshop jobs make their sketch this way too.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .registry import Registry, Tool, ToolContext, params
from .sheet import Sheet

COLORS = {"black": "#1e1e1e", "red": "#e03131", "green": "#2f9e44", "blue": "#1971c2", "orange": "#f08c00", "grey": "#868e96",
          "gray": "#868e96", "purple": "#9c36b5", "brown": "#8d5a2b", "yellow": "#f2c94c"}
FILLS = {"red": "#ffc9c9", "green": "#b2f2bb", "blue": "#a5d8ff", "orange": "#ffd8a8", "yellow": "#ffec99", "grey": "#e9ecef",
         "gray": "#e9ecef", "purple": "#eebefa", "brown": "#e6c9a8"}


def _c(name, table, default):
    if not name:
        return default
    n = str(name).strip().lower()
    return table.get(n) or (n if re.fullmatch(r"#[0-9a-f]{6}", n) else default)


def draw(shapes: list[dict], title: str = "") -> Sheet:
    """Shapes on a 0-100 x 0-70 board (the sheet is 297 x 208 mm: one unit is about 2.9 mm)."""
    sh = Sheet(297, 210, "sketch")
    k = 2.9
    if title:
        sh.text(10, 9, title, 6, "#1e1e1e", hand=True)
    for s in shapes[:300]:
        kind = str(s.get("type") or s.get("kind") or "box").lower()
        col = _c(s.get("color"), COLORS, "#1e1e1e")
        fill = _c(s.get("fill"), FILLS, None) if s.get("fill") else None
        x, y = float(s.get("x", 0)) * k, float(s.get("y", 0)) * k + 14
        w, h = float(s.get("w", s.get("width", 20))) * k, float(s.get("h", s.get("height", 10))) * k
        label = str(s.get("text") or s.get("label") or "")
        size = float(s.get("size", 4.5))
        if kind in ("box", "rect", "rectangle"):
            sh.rect(x, y, w, h, 0.5, col, fill)
            if label:
                sh.text(x + w / 2, y + h / 2, label, size, col, "middle", hand=True)
        elif kind in ("circle", "ellipse"):
            r = min(w, h) / 2 if kind == "circle" else w / 2
            sh.circle(x + r, y + r, r, 0.5, col, fill)
            if label:
                sh.text(x + r, y + r, label, size, col, "middle", hand=True)
        elif kind in ("line", "arrow"):
            x2, y2 = float(s.get("x2", s.get("x", 0) + 10)) * k, float(s.get("y2", s.get("y", 0))) * k + 14
            (sh.arrow if kind == "arrow" else sh.line)(x, y, x2, y2, 0.5, col)
            if label:  # set the label beside the arrow, not struck through it
                mx, my, dx, dy = (x + x2) / 2, (y + y2) / 2, x2 - x, y2 - y
                L = (dx * dx + dy * dy) ** 0.5 or 1.0
                px, py = -dy / L, dx / L   # a unit step across the arrow
                if py > 0:                 # keep the label on the upper side
                    px, py = -px, -py
                fs = size * 0.85
                lw = len(label) * fs * 0.55   # the horizontal label is about this wide
                # push it out far enough that its box clears the (possibly sloped) line: on a steep
                # arrow the width matters, on a flat one the height does.
                off = abs(px) * lw / 2 + abs(py) * fs / 2 + size * 0.5
                sh.text(mx + px * off, my + py * off, label, fs, col, "middle", hand=True)
        elif kind == "text":
            sh.text(x, y, label, size, col, hand=True)
    return sh


def sketch(ctx: ToolContext, shapes: list | None = None, title: str = "", name: str = "") -> str:
    if not shapes or not isinstance(shapes, list):
        return ("ERROR: give shapes: a list like [{\"type\": \"box\", \"x\": 5, \"y\": 5, \"w\": 25, \"h\": 12, \"text\": "
                "\"Kitchen\"}, {\"type\": \"arrow\", \"x\": 30, \"y\": 11, \"x2\": 45, \"y2\": 11}] on a 100 x 70 board.")
    sh = draw([s for s in shapes if isinstance(s, dict)], title)
    folder = ctx.workspace / "sketches"
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^a-z0-9]+', '-', (name or title or 'sketch').lower()).strip('-')[:40] or 'sketch'}"
    made = sh.save(folder, stem, dpi=110, rough=True, kinds=("png", "excalidraw"))
    try:
        from PIL import Image

        from .pictures import picture

        with Image.open(made[0]) as img:
            ctx.image = picture(img)
    except Exception:
        pass
    return (f"Made the sketch: {made[1]} (open it in Excalidraw to edit) and a picture {made[0]}. "
            "The picture is attached: check it shows what was asked.")


def status(ctx: ToolContext) -> dict:
    folder = ctx.workspace / "sketches"
    files = []
    for base in (folder, ctx.workspace / "workshop"):
        if base.is_dir():
            files += [p for p in base.rglob("*.excalidraw")]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for p in files[:40]:
        png = p.with_suffix(".png")
        out.append({"path": str(p), "name": p.name if p.parent == folder else f"{p.parent.name}/{p.name}",
                    "png": str(png) if png.exists() else "", "mtime": p.stat().st_mtime})
    return {"files": out, "folder": str(folder)}


def excalidraw_scene(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def register(reg: Registry) -> None:
    reg.add(Tool("sketch", "Draw a whiteboard sketch (Excalidraw file + picture): plans, diagrams, flows, room layouts. "
                 "shapes: a list on a 100 wide x 70 high board; each {type: box|circle|ellipse|line|arrow|text, x, y, "
                 "w, h (box/circle), x2, y2 (line/arrow), text, color (black/red/blue/green/orange/grey/purple/brown), "
                 "fill (same names), size (letters, mm)}.",
                 params(["shapes"], shapes={"type": "array", "items": {"type": "object"}}, title={"type": "string"},
                        name={"type": "string"}),
                 sketch, describe=lambda a: f"Sketch: {a.get('title') or a.get('name') or 'whiteboard'}"))
