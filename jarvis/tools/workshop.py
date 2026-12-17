"""Workshop: furniture from a plain request ("a small wooden cabinet, two doors, one shelf").

One design (sizes, board, doors, shelves, base) becomes a whole job folder:
- shop-drawing.pdf/.png/.svg: an A3 sheet with front, side section and top views, every dimension, a parts
  table and a title block, at a standard scale (1:5, 1:10...).
- sketch.excalidraw + sketch.png: the same piece as a whiteboard sketch (open it in Excalidraw to doodle on).
- cut-list.csv and nesting pages: every part with its size and edge banding, laid out on full boards
  (2800 x 2070 by default) with the saw kerf, so you know how many sheets to buy.
- hardware.csv: confirmat screws, hinges, shelf pins, back screws, feet, handles, edge banding, boards,
  priced from YOUR price list (Apps > Workshop > Prices; data/workshop/prices.json). No price is guessed.
- build steps: a picture per step (new parts highlighted) with what to drill, where and with which screw.
- model.stl (full size) and print-1toN.stl scaled to fit your 3D printer (thin parts made printable), and
  model.step + .FCStd through FreeCAD when it is installed; a Blender picture when Blender is installed.
- workshop-pack.pdf: all of it in one file to print.

Everything here is arithmetic and drawing done in Python, so the numbers are exact and it works with the
local brain too. Sizes are millimetres: width x height x depth, overall (doors and back included).
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import math
import os
import re
import struct
import subprocess
import time
from dataclasses import dataclass, field
from functools import cmp_to_key
from pathlib import Path
from typing import Any

from .registry import Registry, Tool, ToolContext, params
from .sheet import Sheet, pdf

DEFAULTS = {"width": 600, "height": 450, "depth": 300, "thickness": 18}
WOOD, NEW, BACKC, EDGE = "#e9cf9f", "#f39c4a", "#cfc3ad", "#6b4f2a"

# Everything a job can use, with the unit it is sold in. Prices come only from his own list.
CATALOG: dict[str, dict[str, str]] = {
    "board": {"name": "Board (chipboard / MDF), full sheet", "unit": "sheet"},
    "back": {"name": "Back panel HDF 3 mm, full sheet", "unit": "sheet"},
    "edge": {"name": "Edge banding 22 mm", "unit": "m"},
    "confirmat": {"name": "Confirmat screw 7x50", "unit": "pcs"},
    "cap": {"name": "Cover cap for confirmat", "unit": "pcs"},
    "screw_4x50": {"name": "Chipboard screw 4x50", "unit": "pcs"},
    "dowel": {"name": "Wood dowel 8x35", "unit": "pcs"},
    "glue": {"name": "Wood glue (PVA) 250 g", "unit": "pcs"},
    "shelf_pin": {"name": "Shelf pin 5 mm", "unit": "pcs"},
    "screw_3_5x16": {"name": "Screw 3.5x16 (back, hinges, feet)", "unit": "pcs"},
    "hinge": {"name": "Concealed hinge 35 mm, full overlay, with plate", "unit": "pcs"},
    "handle": {"name": "Handle (holes 96 mm)", "unit": "pcs"},
    "screw_m4x25": {"name": "Handle screw M4x25", "unit": "pcs"},
    "foot": {"name": "Adjustable foot 100 mm", "unit": "pcs"},
    "hanger": {"name": "Cabinet wall hanger (pair = left + right)", "unit": "pcs"},
    "cutting": {"name": "Cutting service (board saw)", "unit": "m"},
}


@dataclass
class Part:
    key: str  # letter on the drawings
    name: str
    qty: int
    length: float  # along the grain
    width: float
    thick: float
    material: str  # board / back
    band: str = ""  # which edges get banding, in words
    band_m: float = 0.0  # banding per piece, metres
    grain: bool = False  # the grain must run along the length (can't be turned on the board)
    boxes: list[tuple[float, float, float, float, float, float]] = field(default_factory=list)  # x, y, z, dx, dy, dz per piece
    step: int = 0


@dataclass
class Design:
    name: str = "Cabinet"
    kind: str = "cabinet"
    width: float = 600
    height: float = 450
    depth: float = 300
    thickness: float = 18
    shelves: int = 1
    doors: int = 2
    back: bool = True
    base: str = "none"  # none / feet / plinth
    joinery: str = "confirmat"  # confirmat / screws / dowels
    mount: str = "floor"  # floor / wall
    handles: bool = True
    grain: bool = False
    material: str = "Chipboard 18 mm, laminated"
    notes: str = ""
    parts: list[Part] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)


def _f(v, default):
    try:
        x = float(str(v).replace(",", "."))
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def _i(v, default):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return default


def mm(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".")


# ---- the design: parts and where each sits ---------------------------------------------------------------
def build(a: dict) -> Design:
    kind = str(a.get("kind") or "cabinet").lower()
    kind = {"bookcase": "shelf", "bookshelf": "shelf", "shelving": "shelf", "open": "shelf", "crate": "box"}.get(kind, kind)
    if kind not in ("cabinet", "shelf", "box"):
        kind = "cabinet"
    d = Design(kind=kind)
    d.name = str(a.get("name") or {"cabinet": "Cabinet", "shelf": "Shelf unit", "box": "Box"}[kind])[:60]
    d.width = min(3000.0, max(120.0, _f(a.get("width"), DEFAULTS["width"])))
    d.height = min(2800.0, max(80.0, _f(a.get("height"), DEFAULTS["height"])))
    d.depth = min(1200.0, max(80.0, _f(a.get("depth"), DEFAULTS["depth"])))
    d.thickness = min(40.0, max(6.0, _f(a.get("thickness"), DEFAULTS["thickness"])))
    t = d.thickness
    default_doors = 0 if kind in ("shelf", "box") else (1 if d.width <= 500 else 2)
    d.doors = max(0, min(4, _i(a.get("doors"), default_doors)))
    d.shelves = max(0, min(12, _i(a.get("shelves"), 0 if kind == "box" else max(0, min(4, round((d.height - 2 * t) / 330) - 1)) or (1 if d.height > 380 else 0))))
    d.back = bool(a.get("back", kind != "box")) if not isinstance(a.get("back"), str) else a.get("back").lower() not in ("no", "false", "0", "none")
    d.base = str(a.get("base") or ("feet" if d.height >= 700 and kind == "cabinet" and str(a.get("mount", "")).lower() != "wall" else "none")).lower()
    d.base = d.base if d.base in ("none", "feet", "plinth") else "none"
    d.mount = "wall" if str(a.get("mount") or "").lower() == "wall" else "floor"
    if d.mount == "wall":
        d.base = "none"
    d.joinery = str(a.get("joinery") or "confirmat").lower()
    d.joinery = d.joinery if d.joinery in ("confirmat", "screws", "dowels") else "confirmat"
    d.handles = bool(a.get("handles", True)) and d.doors > 0
    d.grain = bool(a.get("grain", False))
    d.material = str(a.get("material") or f"Chipboard {mm(t)} mm, laminated")[:60]
    d.notes = str(a.get("notes") or "")[:400]

    bt = 3.0 if d.back else 0.0
    feet_h = 100.0 if d.base == "feet" else 0.0
    plinth = 70.0 if d.base == "plinth" else 0.0
    door_t = t if d.doors else 0.0
    W, H = d.width, d.height
    Hc = H - feet_h  # carcass height
    Dc = d.depth - door_t - bt  # carcass depth (sides)
    if Dc < 60 or Hc < 3 * t or W < 3 * t:
        raise ValueError(f"{mm(W)} x {mm(H)} x {mm(d.depth)} mm is too small for {mm(t)} mm board.")
    inner_w = W - 2 * t
    z_bottom = plinth + feet_h
    z_top = H - t
    parts: list[Part] = []

    def add(p: Part):
        parts.append(p)
        return p

    band_side = "front edge" + (" + top end" if True else "")
    add(Part("A", "Side", 2, Hc, Dc, t, "board", band_side, (Hc + Dc) / 1000, d.grain,
             [(0, 0, feet_h, t, Dc, Hc), (W - t, 0, feet_h, t, Dc, Hc)], 2))
    add(Part("B", "Bottom", 1, inner_w, Dc, t, "board", "front edge", inner_w / 1000, d.grain,
             [(t, 0, z_bottom, inner_w, Dc, t)], 2))
    add(Part("C", "Top", 1, inner_w, Dc, t, "board", "front edge", inner_w / 1000, d.grain,
             [(t, 0, z_top, inner_w, Dc, t)], 3))
    if plinth:
        add(Part("P", "Plinth (kick board)", 1, inner_w, plinth, t, "board", "front edge", inner_w / 1000, d.grain,
                 [(t, 40, 0, inner_w, t, plinth)], 2))
    # shelves: adjustable, evenly spaced between bottom and top
    clear = z_top - (z_bottom + t)
    gaps = d.shelves + 1
    opening = (clear - d.shelves * t) / gaps
    if d.shelves and opening < 60:
        raise ValueError(f"{d.shelves} shelves leave only {mm(opening)} mm between them: use fewer.")
    sw, sd = inner_w - 2, Dc - 20
    shelf_z = [z_bottom + t + opening * (i + 1) + t * i for i in range(d.shelves)]
    if d.shelves:
        add(Part("D", "Shelf (adjustable)", d.shelves, sw, sd, t, "board", "front edge", sw / 1000, d.grain,
                 [(t + 1, 20, z, sw, sd, t) for z in shelf_z], 7))
    if d.back:
        add(Part("E", "Back panel", 1, Hc - 4, W - 4, bt, "back", "", 0, False, [(2, Dc, feet_h + 2, W - 4, bt, Hc - 4)], 5))
    if d.doors:
        gap = 3.0
        dw = (W - gap * (d.doors + 1)) / d.doors
        dh = H - feet_h - plinth - 2 * gap if d.base != "plinth" else H - plinth - 2 * gap
        z0 = (feet_h + plinth) + gap
        boxes = [(gap + i * (dw + gap), -t, z0, dw, t, dh) for i in range(d.doors)]
        add(Part("F", "Door", d.doors, dh, dw, t, "board", "all 4 edges", 2 * (dh + dw) / 1000, d.grain, boxes, 8))
    d.parts = parts

    # ---- hardware ----
    hw: dict[str, float] = {}

    def need(k, n):
        if n:
            hw[k] = hw.get(k, 0) + n

    per_end = 2 if Dc <= 400 else 3
    joints = 2  # bottom + top, each fixed at both ends
    if d.joinery == "confirmat":
        need("confirmat", joints * 2 * per_end + (2 if plinth else 0))
        need("cap", joints * 2 * per_end + (2 if plinth else 0))
    elif d.joinery == "screws":
        need("screw_4x50", joints * 2 * per_end + (2 if plinth else 0))
    else:
        need("dowel", joints * 2 * (per_end + 1) + (4 if plinth else 0))
        need("glue", 1)
    need("shelf_pin", 4 * d.shelves)
    if d.back:
        need("screw_3_5x16", math.ceil(2 * (W + Hc) / 150) + 2 * math.ceil(W / 300))
    hinges_per = 0
    if d.doors:
        dh = parts[-1].length
        hinges_per = 2 if dh <= 900 else (3 if dh <= 1600 else 4)
        need("hinge", hinges_per * d.doors)
        need("screw_3_5x16", hinges_per * d.doors * 4)
    if d.handles:
        need("handle", d.doors)
        need("screw_m4x25", 2 * d.doors)
    if d.base == "feet":
        n_feet = 4 if W <= 900 else 6
        need("foot", n_feet)
        need("screw_3_5x16", 4 * n_feet)
    if d.mount == "wall":
        need("hanger", 2)
    band_total = sum(p.band_m * p.qty for p in parts)
    need("edge", math.ceil(band_total * 1.1 * 10) / 10)  # +10 % for trimming
    d.info = {"Hc": Hc, "Dc": Dc, "bt": bt, "feet_h": feet_h, "plinth": plinth, "door_t": door_t, "inner_w": inner_w,
              "opening": opening, "shelf_z": shelf_z, "z_bottom": z_bottom, "per_end": per_end, "hinges_per": hinges_per,
              "hardware": hw, "band_total": band_total}
    return d


# ---- nesting parts on full boards (MaxRects, best short side fit) -----------------------------------------
def nest(pieces: list[tuple[str, float, float, bool]], sheet_w: float, sheet_h: float, kerf: float = 4, trim: float = 10):
    """pieces: (label, length, width, can_turn). Returns sheets: [{"placed": [(label, x, y, w, h, turned)], "used": m2}]
    and the labels that don't fit on any board."""
    W, H = sheet_w - 2 * trim, sheet_h - 2 * trim
    todo = sorted(pieces, key=lambda p: (max(p[1], p[2]), p[1] * p[2]), reverse=True)
    sheets, too_big = [], []

    def fits(L, Wd, turn):
        return (L + kerf <= W + kerf and Wd + kerf <= H + kerf) or (turn and Wd + kerf <= W + kerf and L + kerf <= H + kerf)

    for p in [p for p in todo if not fits(p[1], p[2], p[3])]:
        too_big.append(p[0])
    todo = [p for p in todo if fits(p[1], p[2], p[3])]
    while todo:
        free = [(0.0, 0.0, W + kerf, H + kerf)]
        placed, left = [], []
        for label, L, Wd, turn in todo:
            best = None
            for fx, fy, fw, fh in free:
                for (pw, ph, turned) in ([(L, Wd, False)] + ([(Wd, L, True)] if turn else [])):
                    if pw + kerf <= fw + 1e-9 and ph + kerf <= fh + 1e-9:
                        score = (min(fw - pw, fh - ph), max(fw - pw, fh - ph), fy, fx)
                        if best is None or score < best[0]:
                            best = (score, fx, fy, pw, ph, turned)
            if best is None:
                left.append((label, L, Wd, turn))
                continue
            _, x, y, pw, ph, turned = best
            placed.append((label, x + trim, y + trim, pw, ph, turned))
            rw, rh = pw + kerf, ph + kerf
            new_free = []
            for fx, fy, fw, fh in free:
                if x >= fx + fw or x + rw <= fx or y >= fy + fh or y + rh <= fy:
                    new_free.append((fx, fy, fw, fh))
                    continue
                if x > fx:
                    new_free.append((fx, fy, x - fx, fh))
                if x + rw < fx + fw:
                    new_free.append((x + rw, fy, fx + fw - x - rw, fh))
                if y > fy:
                    new_free.append((fx, fy, fw, y - fy))
                if y + rh < fy + fh:
                    new_free.append((fx, y + rh, fw, fy + fh - y - rh))
            free = [r for i, r in enumerate(new_free) if not any(
                j != i and r[0] >= o[0] and r[1] >= o[1] and r[0] + r[2] <= o[0] + o[2] and r[1] + r[3] <= o[1] + o[3]
                and (r != o or j < i) for j, o in enumerate(new_free))]
        if not placed:  # nothing fits any more (shouldn't happen after the size check)
            too_big += [p[0] for p in left]
            break
        sheets.append({"placed": placed, "used": sum(p[3] * p[4] for p in placed) / 1e6})
        todo = left
    return sheets, too_big


# ---- 3D: isometric pictures, STL --------------------------------------------------------------------------
C30, S30 = math.cos(math.radians(30)), math.sin(math.radians(30))


def iso(x, y, z):
    """Seen from the front right, above. Front of the piece is y = 0 (y grows to the back)."""
    return ((x + y) * C30, (x - y) * S30 - z)  # x to the right-up, y (to the back) to the left-up, z up


def _cmp(a, b):
    ax0, ay0, az0, adx, ady, adz = a[0]
    bx0, by0, bz0, bdx, bdy, bdz = b[0]
    e = 0.01
    if ax0 + adx <= bx0 + e:
        return -1  # a further left: further away
    if bx0 + bdx <= ax0 + e:
        return 1
    if ay0 >= by0 + bdy - e:
        return -1  # a further back
    if by0 >= ay0 + ady - e:
        return 1
    if az0 + adz <= bz0 + e:
        return -1  # a lower: drawn first
    if bz0 + bdz <= az0 + e:
        return 1
    return 0


def iso_draw(sh: Sheet, boxes: list[tuple[tuple, str]], x0: float, y0: float, w: float, h: float, outline="#3b2a16",
             width=0.3, labels: list[tuple[tuple, str]] | None = None):
    """Draw boxes ((x, y, z, dx, dy, dz), fill) in isometric, fitted into the frame x0, y0, w, h of the sheet."""
    if not boxes:
        return
    pts = [iso(x + i * dx, y + j * dy, z + k * dz) for (x, y, z, dx, dy, dz), _ in boxes for i in (0, 1) for j in (0, 1) for k in (0, 1)]
    minx, maxx = min(p[0] for p in pts), max(p[0] for p in pts)
    miny, maxy = min(p[1] for p in pts), max(p[1] for p in pts)
    s = min(w / max(1e-6, maxx - minx), h / max(1e-6, maxy - miny))
    ox, oy = x0 + (w - (maxx - minx) * s) / 2 - minx * s, y0 + (h - (maxy - miny) * s) / 2 - miny * s

    def P(x, y, z):
        u, v = iso(x, y, z)
        return (ox + u * s, oy + v * s)

    for (x, y, z, dx, dy, dz), fill in sorted(boxes, key=cmp_to_key(_cmp)):
        top = [P(x, y, z + dz), P(x + dx, y, z + dz), P(x + dx, y + dy, z + dz), P(x, y + dy, z + dz)]
        front = [P(x, y, z), P(x + dx, y, z), P(x + dx, y, z + dz), P(x, y, z + dz)]
        right = [P(x + dx, y, z), P(x + dx, y + dy, z), P(x + dx, y + dy, z + dz), P(x + dx, y, z + dz)]
        sh.poly(front, width, outline, fill=shade(fill, 0.92))
        sh.poly(right, width, outline, fill=shade(fill, 0.78))
        sh.poly(top, width, outline, fill=fill)
    for (x, y, z), text in labels or []:
        px, py = P(x, y, z)
        sh.text(px, py, text, 3.2, "#7a2d00", "middle", bold=True)


def shade(hexcolor: str, f: float) -> str:
    h = hexcolor.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return "#%02x%02x%02x" % (int(r * f), int(g * f), int(b * f))


def stl_bytes(boxes: list[tuple[float, float, float, float, float, float]], scale: float = 1.0, name: str = "jarvis") -> bytes:
    """A binary STL of axis-aligned boxes (millimetres x scale)."""
    tris = []
    for x, y, z, dx, dy, dz in boxes:
        v = [(x + i * dx, y + j * dy, z + k * dz) for k in (0, 1) for j in (0, 1) for i in (0, 1)]
        v = [(a * scale, b * scale, c * scale) for a, b, c in v]
        faces = [((0, 2, 3, 1), (0, 0, -1)), ((4, 5, 7, 6), (0, 0, 1)), ((0, 1, 5, 4), (0, -1, 0)),
                 ((2, 6, 7, 3), (0, 1, 0)), ((0, 4, 6, 2), (-1, 0, 0)), ((1, 3, 7, 5), (1, 0, 0))]
        for (a, b, c, d), n in faces:
            tris.append((n, v[a], v[b], v[c]))
            tris.append((n, v[a], v[c], v[d]))
    out = bytearray(name.encode()[:80].ljust(80, b" "))
    out += struct.pack("<I", len(tris))
    for n, a, b, c in tris:
        out += struct.pack("<12fH", *n, *a, *b, *c, 0)
    return bytes(out)


def print_boxes(boxes, scale: float, min_wall: float = 1.2):
    """Boxes for a scale model: any side thinner than min_wall (after scaling) is thickened toward the model's middle."""
    xs = [b[0] + b[3] / 2 for b in boxes]
    ys = [b[1] + b[4] / 2 for b in boxes]
    zs = [b[2] + b[5] / 2 for b in boxes]
    mid = (sum(xs) / len(xs), sum(ys) / len(ys), sum(zs) / len(zs))
    out = []
    need = min_wall / scale
    for b in boxes:
        p, s = list(b[:3]), list(b[3:])
        for ax in range(3):
            if s[ax] < need:
                grow = need - s[ax]
                if p[ax] + s[ax] / 2 > mid[ax]:
                    p[ax] -= grow  # it sits beyond the middle: grow inward
                s[ax] = need
        out.append((*p, *s))
    return out


# ---- prices ------------------------------------------------------------------------------------------
def prices_path(ctx: ToolContext) -> Path:
    return ctx.data_dir / "workshop" / "prices.json"


def load_prices(ctx: ToolContext) -> dict[str, dict]:
    out = {k: {"name": v["name"], "unit": v["unit"], "price": None, "code": ""} for k, v in CATALOG.items()}
    for k, v in ((ctx.cfg.get("workshop") or {}).get("prices") or {}).items():
        if k in out and v is not None:
            out[k]["price"] = _f(v, None)
    try:
        saved = json.loads(prices_path(ctx).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    for k, v in saved.items():
        if k in out and isinstance(v, dict):
            for f in ("name", "price", "code"):
                if v.get(f) not in (None, ""):
                    out[k][f] = _f(v[f], None) if f == "price" else str(v[f])[:80]
    return out


def workshop_prices(ctx: ToolContext, set: dict | None = None, currency: str = "") -> str:  # noqa: A002
    """Show or change the Workshop price list. set: {"hinge": 2.4, "board": {"price": 58, "name": "Egger W1000 18 mm"}}."""
    cur = load_prices(ctx)
    path = prices_path(ctx)
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    changed = []
    for k, v in (set or {}).items():
        if k not in CATALOG:
            return f"ERROR: there is no item '{k}'. Items: {', '.join(CATALOG)}."
        entry = saved.get(k, {}) if isinstance(saved.get(k), dict) else {}
        if isinstance(v, dict):
            for f in ("price", "name", "code"):
                if f in v:
                    entry[f] = v[f]
        else:
            entry["price"] = None if v in (None, "") else _f(v, None)
        saved[k] = entry
        changed.append(k)
    if currency:
        saved["_currency"] = str(currency)[:5]
    if changed or currency:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
        cur = load_prices(ctx)
    cur_name = saved.get("_currency") or (ctx.cfg.get("workshop") or {}).get("currency") or "EUR"
    lines = [f"{k}: {v['name']} = " + (f"{v['price']:.2f} {cur_name}/{v['unit']}" if v["price"] is not None else "no price yet")
             for k, v in cur.items()]
    return ("Saved. " if changed else "") + "Workshop prices:\n" + "\n".join(lines)


def currency(ctx: ToolContext) -> str:
    try:
        c = json.loads(prices_path(ctx).read_text(encoding="utf-8")).get("_currency")
    except (OSError, ValueError, AttributeError):
        c = None
    return c or (ctx.cfg.get("workshop") or {}).get("currency") or "EUR"


def status(ctx: ToolContext) -> dict:
    prices = load_prices(ctx)
    jobs = []
    base = ctx.workspace / "workshop"
    if base.is_dir():
        for d in sorted((p for p in base.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)[:12]:
            try:
                name = json.loads((d / "design.json").read_text(encoding="utf-8")).get("design", {}).get("name") or d.name
            except (OSError, ValueError):
                name = d.name
            png = d / "shop-drawing.png"
            pack = d / "workshop-pack.pdf"
            jobs.append({"name": name, "folder": str(d), "png": str(png) if png.exists() else "",
                         "pack": str(pack) if pack.exists() else "", "mtime": d.stat().st_mtime})
    return {"prices": [{"key": k, **v} for k, v in prices.items()], "currency": currency(ctx), "jobs": jobs,
            "board": (ctx.cfg.get("workshop") or {}).get("board", "2800x2070")}


# ---- the sheets ----------------------------------------------------------------------------------------
SCALES = [1, 2, 2.5, 5, 10, 20, 25, 50]


def pick_scale(need_w: float, need_h: float, room_w: float, room_h: float) -> float:
    for k in SCALES:
        if need_w / k <= room_w and need_h / k <= room_h:
            return k
    return SCALES[-1]


def frame(sh: Sheet, d: Design, title: str, scale_text: str, sheet_no: str):
    W, H = sh.w, sh.h
    sh.rect(10, 10, W - 20, H - 20, 0.6)
    bx, by, bw, bh = W - 10 - 180, H - 10 - 32, 180, 32
    sh.rect(bx, by, bw, bh, 0.5)
    for yy in (by + 12, by + 22):
        sh.line(bx, yy, bx + bw, yy, 0.25)
    sh.line(bx + 110, by + 12, bx + 110, by + bh, 0.25)
    sh.text(bx + 3, by + 6, f"{d.name}  —  {title}", 4.6, bold=True)
    sh.text(bx + 3, by + 17, f"{mm(d.width)} x {mm(d.height)} x {mm(d.depth)} mm (W x H x D), {d.material}", 2.9)
    sh.text(bx + 3, by + 27, "Made by JARVIS Workshop. All sizes in mm.", 2.6, "#555555")
    sh.text(bx + 113, by + 17, f"Scale {scale_text}", 2.9)
    sh.text(bx + 113, by + 27, f"{dt.date.today():%d.%m.%Y}   sheet {sheet_no}", 2.9)


def shop_drawing(d: Design) -> Sheet:
    sh = Sheet(420, 297, "shop drawing")
    i = d.info
    W, H, D, t = d.width, d.height, d.depth, d.thickness
    k = pick_scale(W + D, H + D, 183, 188)
    s = 1 / k
    gap = 20
    fx, fy = 30, 38  # front view top-left
    # ---- FRONT (doors left off, their outline dashed) ----
    sh.text(fx, fy - 21, "FRONT (doors off)", 3.6, bold=True)
    base_y = fy + H * s  # floor line on paper

    def FY(z):
        return base_y - z * s

    def FX(x):
        return fx + x * s

    for p in d.parts:
        if p.material == "back" or p.name == "Door":
            continue
        for (x, y, z, dx, dy, dz) in p.boxes:
            sh.rect(FX(x), FY(z + dz), dx * s, dz * s, 0.4, fill=WOOD if p.name != "Plinth (kick board)" else shade(WOOD, 0.85))
    if d.base == "feet":
        for fxx in (40, W - 40):
            sh.rect(FX(fxx - 15), FY(i["feet_h"]), 30 * s, i["feet_h"] * s, 0.3, fill="#888888")
    for p in d.parts:
        if p.name == "Door":
            for (x, y, z, dx, dy, dz) in p.boxes:
                sh.rect(FX(x), FY(z + dz), dx * s, dz * s, 0.25, "#2e6fd1", dash=(2, 1.2))
    sh.dim_h(FX(0), FX(W), fy - 8, fy, mm(W))
    sh.dim_h(FX(t), FX(W - t), FY(i["z_bottom"] + t) - 4 if not d.shelves else FY(i["shelf_z"][0] + t) - 4, FY(i["z_bottom"] + t),
             f"inside {mm(i['inner_w'])}", 2.6)
    sh.dim_v(FY(0), FY(H), FX(0) - 10, FX(0), mm(H))
    # chain of clear openings on the right
    zs = [i["z_bottom"] + t] + [z for z0 in i["shelf_z"] for z in (z0, z0 + t)] + [H - t]
    for a, b in zip(zs[0::2], zs[1::2]):
        sh.dim_v(FY(a), FY(b), FX(W) + 8, FX(W), mm(b - a), 2.6)
    # ---- SIDE (section through the middle) ----
    sx = FX(W) + gap + 10
    sh.text(sx, fy - 21, "SIDE (cut through the middle)", 3.6, bold=True)

    def SX(y):
        return sx + (y + i["door_t"]) * s

    side = d.parts[0]
    x, y, z, dx, dy, dz = side.boxes[0]
    sh.rect(SX(0), FY(z + dz), dy * s, dz * s, 0.4, fill="#f6ead2")
    for p in d.parts:
        if p.name in ("Bottom", "Top", "Shelf (adjustable)", "Plinth (kick board)"):
            for (x, y, z, dx, dy, dz) in p.boxes:
                sh.rect(SX(y), FY(z + dz), dy * s, dz * s, 0.45, fill=shade(WOOD, 0.8))
        if p.name == "Back panel":
            for (x, y, z, dx, dy, dz) in p.boxes:
                sh.rect(SX(y), FY(z + dz), dy * s, dz * s, 0.4, fill=BACKC)
        if p.name == "Door":
            x, y, z, dx, dy, dz = p.boxes[0]
            sh.rect(SX(y), FY(z + dz), dy * s, dz * s, 0.4, fill=WOOD)
    if d.shelves:
        z0 = i["shelf_z"][0]
        sh.dim_h(SX(0), SX(20), FY(z0 + t) - 5, FY(z0 + t), "20", 2.4)
    sh.dim_h(SX(-i["door_t"]), SX(i["Dc"] + i["bt"]), fy - 8, fy, mm(D))
    sh.dim_h(SX(0), SX(i["Dc"]), FY(0) + 9, FY(0), f"side {mm(i['Dc'])}", 2.6)
    # ---- TOP view ----
    ty = base_y + gap + 4
    sh.text(fx, ty - 6, "TOP (seen from above)", 3.6, bold=True)

    def TY(y):
        return ty + (y + i["door_t"]) * s

    for p in d.parts:
        for (x, y, z, dx, dy, dz) in p.boxes:
            if p.name in ("Side", "Top", "Door", "Back panel"):
                sh.rect(FX(x), TY(y), dx * s, dy * s, 0.4, fill=BACKC if p.name == "Back panel" else WOOD)
    sh.dim_v(TY(-i["door_t"]), TY(i["Dc"] + i["bt"]), FX(0) - 10, FX(0), mm(D))
    if d.doors:
        sh.text(FX(W / 2), TY(-i["door_t"]) - 3, "front", 2.6, "#555555", "middle")
    # ---- right column: 3D view, parts, notes ----
    cx = 262
    boxes = [(b, NEW if p.name == "Door" else (BACKC if p.material == "back" else WOOD)) for p in d.parts for b in p.boxes]
    sh.text(cx, 24, "3D VIEW", 3.6, bold=True)
    iso_draw(sh, boxes, cx, 28, 146, 78)
    rows = [[p.key, p.name, p.qty, mm(p.length), mm(p.width), mm(p.thick), p.band or "-"] for p in d.parts]
    y = sh.table(cx, 112, [("#", 7, "c"), ("Part", 40, "l"), ("Qty", 10, "r"), ("Length", 17, "r"), ("Width", 17, "r"),
                           ("Thk", 11, "r"), ("Edge banding", 44, "l")], rows, 2.7, 5.2)
    note = [f"Board: {d.material}. Length = along the grain" + (" (keep it: wood-look board)" if d.grain else "") + ".",
            {"confirmat": f"Joints: confirmat 7x50, {i['per_end']} per joint end: 7 mm hole through the side, 5 mm x 50 mm into the panel edge, 9 mm from the face.",
             "screws": f"Joints: chipboard screws 4x50, {i['per_end']} per end, 3 mm pilot hole.",
             "dowels": f"Joints: dowels 8x35 with glue, {i['per_end'] + 1} per end, 8 mm holes 13 mm deep in the face / 23 mm in the edge."}[d.joinery]]
    if d.shelves:
        note.append("Shelf pins: 5 mm holes 12 mm deep, 37 mm from the front and back edge, every 32 mm.")
    if d.doors:
        note.append(f"Hinges: 35 mm cup 13 mm deep, centre 22.5 mm from the door edge, 100 mm from the ends ({i['hinges_per']} per door).")
    if d.back:
        note.append("Back: 3 mm HDF, screwed on every 150 mm; check the diagonals are equal first.")
    if d.notes:
        note.append(d.notes)
    sh.text(cx, y + 6, "NOTES", 3.4, bold=True)
    sh.wrap(cx + 1, y + 12, "\n".join("• " + n for n in note), 138, 2.7)
    frame(sh, d, "shop drawing", f"1:{mm(k)}", "1")
    return sh


def sketch(d: Design) -> Sheet:
    """Whiteboard version: the front, the side and a 3D look, hand-lettered sizes."""
    sh = Sheet(297, 210, "sketch")
    i = d.info
    W, H, D = d.width, d.height, d.depth
    s = min(150 / (W + D), 120 / H)
    fx, fy = 22, 30
    sh.text(fx, 16, f"{d.name} — {mm(W)} x {mm(H)} x {mm(D)}", 6, "#1e1e1e", hand=True)
    sh.rect(fx, fy, W * s, H * s, 0.6, "#1e1e1e")
    for p in d.parts:
        if p.name in ("Shelf (adjustable)", "Bottom", "Top"):
            for (x, y, z, dx, dy, dz) in p.boxes:
                sh.line(fx + x * s, fy + (H - z - dz / 2) * s, fx + (x + dx) * s, fy + (H - z - dz / 2) * s, 0.45, "#1e1e1e")
    for p in d.parts:
        if p.name == "Door":
            for (x, y, z, dx, dy, dz) in p.boxes[1:]:
                sh.line(fx + x * s - 1.5, fy + 2, fx + x * s - 1.5, fy + H * s - 2, 0.45, "#1971c2")
            for (x, y, z, dx, dy, dz) in p.boxes:
                hx = x + (dx - 20 if p.boxes.index((x, y, z, dx, dy, dz)) % 2 == 0 and len(p.boxes) > 1 else 20)
                sh.line(fx + hx * s, fy + (H - z - dz / 2) * s - 5, fx + hx * s, fy + (H - z - dz / 2) * s + 5, 0.8, "#1971c2")
    sh.arrow(fx, fy + H * s + 9, fx + W * s, fy + H * s + 9, 0.45, "#e03131", both=True)
    sh.text(fx + W * s / 2, fy + H * s + 15, mm(W), 5, "#e03131", "middle", hand=True)
    sh.arrow(fx - 8, fy, fx - 8, fy + H * s, 0.45, "#e03131", both=True)
    sh.text(fx - 13, fy + H * s / 2, mm(H), 5, "#e03131", "middle", vertical=True, hand=True)
    sx = fx + W * s + 22
    sh.rect(sx, fy, D * s, H * s, 0.6, "#1e1e1e")
    sh.arrow(sx, fy + H * s + 9, sx + D * s, fy + H * s + 9, 0.45, "#e03131", both=True)
    sh.text(sx + D * s / 2, fy + H * s + 15, mm(D), 5, "#e03131", "middle", hand=True)
    sh.text(sx + D * s / 2, fy - 5, "side", 4, "#868e96", "middle", hand=True)
    sh.text(fx + W * s / 2, fy - 5, "front", 4, "#868e96", "middle", hand=True)
    boxes = [(b, "#ffffff") for p in d.parts for b in p.boxes if p.name != "Door"]
    iso_draw(sh, boxes, sx + D * s + 14, 40, 275 - (sx + D * s + 14), 110, outline="#1e1e1e", width=0.45)
    lines = [f"{mm(d.thickness)} mm board, {d.material}",
             f"{d.shelves} shel{'f' if d.shelves == 1 else 'ves'}, {d.doors} door{'s' if d.doors != 1 else ''}"
             + (", feet" if d.base == "feet" else ", plinth" if d.base == "plinth" else "") + (", on the wall" if d.mount == "wall" else "")]
    y = 160
    for ln in lines:
        sh.text(175, y, ln, 4.2, "#1e1e1e", hand=True)
        y += 8
    return sh


def cut_pages(d: Design, sheets_board, sheets_back, board_size, cur: str, prices: dict, hw_rows: list, total: float | None,
              missing: list[str]) -> list[Sheet]:
    pages = []
    # page: cut list + hardware
    sh = Sheet(420, 297, "cut list")
    rows = [[p.key, p.name, p.qty, mm(p.length), mm(p.width), mm(p.thick), "board" if p.material == "board" else "HDF 3 mm",
             p.band or "-", "yes" if p.grain else "-"] for p in d.parts]
    sh.text(20, 22, "CUT LIST", 5, bold=True)
    y = sh.table(20, 28, [("#", 8, "c"), ("Part", 44, "l"), ("Qty", 10, "r"), ("Length", 18, "r"), ("Width", 18, "r"),
                          ("Thk", 11, "r"), ("Material", 24, "l"), ("Edge banding", 34, "l"), ("Grain", 12, "c")], rows, 2.8, 5.6)
    y = sh.wrap(20, y + 6, f"Length runs along the grain. Saw kerf allowed: {mm(board_size[2])} mm. Boards: "
                f"{len(sheets_board)} x {mm(board_size[0])} x {mm(board_size[1])} mm" + (f", HDF: {len(sheets_back)} sheet(s)" if sheets_back else "")
                + f". Edge banding: {d.info['band_total']:.1f} m (+10 % to trim).", 175, 2.8)
    sh.text(215, 22, "HARDWARE AND MATERIALS", 5, bold=True)
    y2 = sh.table(215, 28, [("Item", 92, "l"), ("Qty", 18, "r"), ("Unit", 12, "l"), ("Price", 25, "r"), ("Sum", 30, "r")],
                  hw_rows, 2.8, 5.6)
    if total is not None:
        sh.text(215 + 177 - 1.2, y2 + 6, f"Total: {total:.2f} {cur}" + (" (some items have no price)" if missing else ""), 3.4,
                anchor="end", bold=True)
    if missing:
        sh.wrap(215, y2 + 14, "No price yet for: " + ", ".join(missing) + ". Add prices in Apps > Workshop > Prices.", 175, 2.7,
                color="#a33")
    frame(sh, d, "cut list and hardware", "-", "2")
    pages.append(sh)
    # nesting pages: two boards per page
    labels_by = {}
    for p in d.parts:
        labels_by[p.key] = p
    all_sheets = [("Board", s, board_size, n + 1) for n, s in enumerate(sheets_board)] + [("HDF 3 mm", s, board_size, n + 1) for n, s in enumerate(sheets_back)]
    for n in range(0, len(all_sheets), 2):
        sh = Sheet(420, 297, "nesting")
        for j, (what, s, (bw, bh, kerf), no) in enumerate(all_sheets[n:n + 2]):
            x0, y0 = 20, 22 + j * 125
            k = min(380 / bw, 105 / bh)
            sh.text(x0, y0 - 4, f"{what} {no}: {mm(bw)} x {mm(bh)}, used {s['used']:.2f} m² of {bw * bh / 1e6:.2f} "
                    f"({100 * s['used'] / (bw * bh / 1e6):.0f} %)", 3.4, bold=True)
            sh.rect(x0, y0, bw * k, bh * k, 0.5, fill="#f1f1f1")
            for label, x, y, w, h, turned in s["placed"]:
                key = label.split("-")[0]
                sh.rect(x0 + x * k, y0 + y * k, w * k, h * k, 0.35, fill=WOOD if what == "Board" else BACKC)
                if w * k > 9 and h * k > 5:
                    sh.text(x0 + (x + w / 2) * k, y0 + (y + h / 2) * k - (1.6 if h * k > 9 else 0), label, 2.8, anchor="middle", bold=True)
                    if h * k > 9:
                        sh.text(x0 + (x + w / 2) * k, y0 + (y + h / 2) * k + 2.2, f"{mm(w)} x {mm(h)}", 2.3, "#333333", "middle")
        frame(sh, d, "boards and how to cut them", "-", f"{3 + n // 2}")
        pages.append(sh)
    return pages


def steps(d: Design) -> list[tuple[str, str, list[Part], list[Part]]]:
    """(title, what to do, parts already in, new parts) for every build step."""
    i = d.info
    P = {p.name: p for p in d.parts}
    out = []
    join = {"confirmat": f"{i['per_end']} confirmat screws 7x50 per end (drill 7 mm through the side, 5 mm into the edge, 50 mm deep)",
            "screws": f"{i['per_end']} screws 4x50 per end (3 mm pilot holes)",
            "dowels": f"{i['per_end'] + 1} dowels 8x35 with glue per end, clamp until dry"}[d.joinery]
    out.append(("Cut, band and mark", "Cut every part to the cut list (or have the store's saw do it). Band the edges listed. "
                "Write each part's letter on its back face. Mark the joints on the sides: " +
                ("bottom flush with the lower end" if i['z_bottom'] - i['feet_h'] < 0.5 else f"bottom {mm(i['z_bottom'] - i['feet_h'])} mm up from the lower end")
                + ", top flush with the top end." +
                (" Drill the shelf pin rows (5 mm, 12 mm deep) before assembly: it is much easier flat." if d.shelves else ""), [], [P["Side"], P["Bottom"], P["Top"]]))
    have = []
    first = [P["Side"]]
    left_side = Part("A", "Side", 1, P["Side"].length, P["Side"].width, d.thickness, "board", boxes=P["Side"].boxes[:1])
    right_side = Part("A", "Side", 1, P["Side"].length, P["Side"].width, d.thickness, "board", boxes=P["Side"].boxes[1:])
    new = [left_side, P["Bottom"]] + ([P["Plinth (kick board)"]] if "Plinth (kick board)" in P else [])
    out.append(("Bottom onto the left side", f"Lay the left side flat, inside up. Stand the bottom on it, front edges flush. Fix it with {join}.",
                have, new))
    have = have + new
    out.append(("Top", f"Fix the top the same way, flush with the side's top end and front edge.", have, [P["Top"]]))
    have = have + [P["Top"]]
    out.append(("Right side", "Put the right side on and fix the top and bottom to it the same way.", have, [right_side]))
    have = have + [right_side]
    if d.back:
        out.append(("Back panel", "Lay the carcass on its front. Measure both diagonals and push it until they are equal: now it is square. "
                    f"Screw the back on with 3.5x16 screws every 150 mm, 9 mm in from the edges.", have, [P["Back panel"]]))
        have = have + [P["Back panel"]]
    if d.base == "feet":
        feet = Part("G", "Foot", 1, 100, 40, 40, "hw",
                    boxes=[(x, y, 0, 40, 40, i["feet_h"]) for x in (30, d.width - 70) for y in (30, i["Dc"] - 70)])
        out.append(("Feet", "Turn it upside down and screw the feet on, 30 mm in from the corners (4 screws 3.5x16 each).", have, [feet]))
        have = have + [feet]
    if d.mount == "wall":
        out.append(("Wall hangers", "Fit the two cabinet hangers in the top corners inside, then hang it on the rail or "
                    "screws in the wall (use plugs that suit the wall).", have, []))
    if d.shelves:
        out.append(("Shelves", "Push 4 shelf pins in per shelf at the height you want and lay the shelves on them.", have, [P["Shelf (adjustable)"]]))
        have = have + [P["Shelf (adjustable)"]]
    if d.doors:
        out.append(("Doors", f"Drill {i['hinges_per']} hinge cups per door (35 mm, 13 mm deep, 22.5 mm from the edge, 100 mm from the ends). "
                    "Screw the hinges into the cups, clip the doors onto the plates screwed to the sides, "
                    "then adjust with the hinge screws until the gaps are even (3 mm).", have, [P["Door"]]))
        have = have + [P["Door"]]
        if d.handles:
            out.append(("Handles", "Mark the handle holes (96 mm apart), drill 4.5 mm through the door and fix with M4x25 screws.", have, []))
    return out


def step_pages(d: Design) -> list[Sheet]:
    pages, cells = [], steps(d)
    per = 6
    for n in range(0, len(cells), per):
        sh = Sheet(420, 297, "build steps")
        sh.text(20, 20, "BUILD STEPS", 5, bold=True)
        for j, (title, text, have, new) in enumerate(cells[n:n + per]):
            col, row = j % 3, j // 3
            x0, y0 = 20 + col * 130, 28 + row * 112
            sh.rect(x0, y0, 124, 106, 0.3, "#999999")
            sh.text(x0 + 3, y0 + 6, f"{n + j + 1}. {title}", 3.8, bold=True)
            boxes = [(b, BACKC if p.material == "back" else WOOD) for p in have for b in p.boxes] + \
                    [(b, NEW) for p in new for b in p.boxes]
            if n + j == 0:  # first step: the parts flat on the bench
                boxes = []
                xx = 0
                for p in d.parts:
                    for _ in range(min(p.qty, 2)):
                        boxes.append(((xx, 0, 0, p.width, p.length, p.thick), BACKC if p.material == "back" else WOOD))
                        xx += p.width + 40
            iso_draw(sh, boxes, x0 + 6, y0 + 11, 112, 58)
            sh.wrap(x0 + 3, y0 + 75, text, 118, 2.6)
        frame(sh, d, "build steps", "-", f"S{n // per + 1}")
        pages.append(sh)
    return pages


# ---- FreeCAD (STEP) and Blender (picture) ---------------------------------------------------------------
def freecad_script(d: Design) -> str:
    rows = [(f"{p.key}{n + 1}_{re.sub(r'[^A-Za-z]+', '_', p.name).strip('_')}", b) for p in d.parts for n, b in enumerate(p.boxes)]
    lines = ["import FreeCAD as App, Part", "doc = App.newDocument('Workshop')"]
    for name, (x, y, z, dx, dy, dz) in rows:
        lines.append(f"o = doc.addObject('Part::Box', '{name}'); o.Length, o.Width, o.Height = {dx:.3f}, {dy:.3f}, {dz:.3f}; "
                     f"o.Placement.Base = App.Vector({x:.3f}, {y:.3f}, {z:.3f})")
    lines += ["doc.recompute()",
              "import os",
              "out = os.environ['JARVIS_WORKSHOP_OUT']",
              "doc.saveAs(os.path.join(out, 'model.FCStd'))",
              "Part.export(doc.Objects, os.path.join(out, 'model.step'))",
              "print('JARVIS step ok')"]
    return "\n".join(lines) + "\n"


def blender_script(d: Design) -> str:
    rows = [(p.name, b, p.material) for p in d.parts for b in p.boxes]
    data = json.dumps([[n, [round(v, 3) for v in b], m] for n, b, m in rows])
    return f'''import bpy, json, os, math, mathutils
bpy.ops.wm.read_factory_settings(use_empty=True)
out = os.environ["JARVIS_WORKSHOP_OUT"]
def mat(name, rgb):
    m = bpy.data.materials.new(name); m.use_nodes = True
    b = m.node_tree.nodes.get("Principled BSDF")
    if b: b.inputs["Base Color"].default_value = (*rgb, 1); b.inputs["Roughness"].default_value = 0.55
    return m
wood, back, door = mat("wood", (0.78, 0.58, 0.33)), mat("back", (0.6, 0.55, 0.47)), mat("door", (0.72, 0.5, 0.28))
for name, (x, y, z, dx, dy, dz), m in json.loads({data!r}):
    bpy.ops.mesh.primitive_cube_add(size=1, location=((x + dx / 2) / 1000, -(y + dy / 2) / 1000, (z + dz / 2) / 1000))
    o = bpy.context.active_object; o.name = name; o.scale = (dx / 1000, dy / 1000, dz / 1000)
    o.data.materials.append(back if m == "back" else door if name == "Door" else wood)
    bv = o.modifiers.new("bevel", "BEVEL"); bv.width = 0.0008; bv.segments = 2
bpy.ops.mesh.primitive_plane_add(size=20, location=(0, 0, 0))
sc = bpy.context.scene
pts = [o.matrix_world @ mathutils.Vector(c) for o in sc.objects if o.type == "MESH" and o.name != "Plane" for c in o.bound_box]
mid = sum(pts, mathutils.Vector()) / len(pts)
bpy.ops.object.camera_add(location=(mid.x + 1.6, mid.y - 2.0, mid.z + 1.1))
cam = sc.camera = bpy.context.active_object
cam.rotation_euler = (mid - cam.location).to_track_quat("-Z", "Y").to_euler()
sc.render.resolution_x, sc.render.resolution_y = 1280, 960
bpy.context.view_layer.update()
at, _ = cam.camera_fit_coords(bpy.context.evaluated_depsgraph_get(), [c for p in pts for c in p])
cam.location = at + (at - mid) * 0.12
bpy.ops.object.light_add(type="SUN", rotation=(0.8, 0.2, 0.6)); bpy.context.active_object.data.energy = 3.5
bpy.ops.object.light_add(type="SUN", rotation=(1.1, 0, 2.4)); bpy.context.active_object.data.energy = 1.2
sc.world = bpy.data.worlds.new("w"); sc.world.color = (0.9, 0.9, 0.9)
sc.render.filepath = os.path.join(out, "render.png")
for eng in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "CYCLES"):
    try:
        sc.render.engine = eng
        if eng == "CYCLES": sc.cycles.samples = 32
        bpy.ops.render.render(write_still=True); print("JARVIS render ok", eng); break
    except Exception as e:
        print("JARVIS render failed", eng, e)
bpy.ops.wm.save_as_mainfile(filepath=os.path.join(out, "model.blend"))
'''


def _wait_for(paths: list[Path], seconds: float, stopped=None) -> bool:
    """Some Windows launchers (FreeCADCmd, Blender) hand the work on and return early: wait until the files are
    there and have stopped growing."""
    end, last = time.time() + seconds, None
    while time.time() < end and not (stopped and stopped()):
        if all(p.exists() for p in paths):
            sizes = [p.stat().st_size for p in paths]
            if sizes == last and all(sizes):
                return True
            last = sizes
        time.sleep(0.5)
    return all(p.exists() for p in paths)


def _tidy(folder: Path) -> None:
    import shutil

    shutil.rmtree(folder / "__pycache__", ignore_errors=True)


def _run_cad(exe: str | None, argv: list[str], script: str, folder: Path, name: str, timeout: float) -> str:
    if not exe:
        return ""
    path = folder / name
    path.write_text(script, encoding="utf-8")
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        proc = subprocess.run([exe, *argv, str(path)], capture_output=True, text=True, errors="replace", timeout=timeout,
                              env={**os.environ, "JARVIS_WORKSHOP_OUT": str(folder), "PYTHONDONTWRITEBYTECODE": "1"}, cwd=str(folder), stdin=subprocess.DEVNULL, **kwargs)
        return (proc.stdout or "") + (proc.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"failed: {e}"


# ---- the tool -----------------------------------------------------------------------------------------
def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:30] or "piece"


def workshop(ctx: ToolContext, kind: str = "cabinet", name: str = "", width: float | None = None, height: float | None = None,
             depth: float | None = None, thickness: float | None = None, shelves: int | None = None, doors: int | None = None,
             back: bool = True, base: str = "", joinery: str = "", mount: str = "", handles: bool = True, grain: bool = False,
             material: str = "", notes: str = "", printer: str = "", print_scale: float | None = None, cad: bool = True) -> str:
    args = {k: v for k, v in dict(kind=kind, name=name, width=width, height=height, depth=depth, thickness=thickness, shelves=shelves,
                                  doors=doors, back=back, base=base, joinery=joinery, mount=mount, handles=handles, grain=grain,
                                  material=material, notes=notes).items() if v not in (None, "")}
    try:
        d = build(args)
    except ValueError as e:
        return f"ERROR: {e}"
    wcfg = ctx.cfg.get("workshop") or {}
    bw, bh = (_f(x, y) for x, y in zip(str(wcfg.get("board", "2800x2070")).lower().split("x"), (2800, 2070)))
    kerf = _f(wcfg.get("kerf"), 4)
    folder = ctx.workspace / "workshop" / f"{time.strftime('%Y%m%d-%H%M%S')}-{_slug(d.name)}"
    folder.mkdir(parents=True, exist_ok=True)
    made: list[Path] = []

    # nesting
    pieces_board, pieces_back = [], []
    for p in d.parts:
        for n in range(p.qty):
            lab = f"{p.key}{n + 1}" if p.qty > 1 else p.key
            (pieces_back if p.material == "back" else pieces_board).append((lab, p.length, p.width, not p.grain))
    sheets_board, big1 = nest(pieces_board, bw, bh, kerf)
    sheets_back, big2 = nest(pieces_back, bw, bh, kerf)
    if big1 or big2:
        return f"ERROR: these parts are bigger than a {mm(bw)} x {mm(bh)} board: {', '.join(big1 + big2)}."

    # hardware with prices
    prices = load_prices(ctx)
    cur = currency(ctx)
    qty = dict(d.info["hardware"])
    qty["board"] = len(sheets_board)
    if sheets_back:
        qty["back"] = len(sheets_back)
    order = ["board", "back", "edge", "confirmat", "cap", "screw_4x50", "dowel", "glue", "shelf_pin", "screw_3_5x16", "hinge",
             "handle", "screw_m4x25", "foot", "hanger"]
    hw_rows, missing, total = [], [], 0.0
    csv_rows = []
    for key in order:
        n = qty.get(key)
        if not n:
            continue
        item = prices[key]
        price = item["price"]
        sub = None if price is None else round(price * n, 2)
        if price is None:
            missing.append(item["name"])
        else:
            total += sub
        nm = item["name"] + (f" [{item['code']}]" if item.get("code") else "")
        hw_rows.append([nm, mm(n), item["unit"], "-" if price is None else f"{price:.2f}", "-" if sub is None else f"{sub:.2f}"])
        csv_rows.append([key, item["name"], item.get("code", ""), n, item["unit"], "" if price is None else price, "" if sub is None else sub])
    total_r = round(total, 2) if any(r[5] != "" for r in csv_rows) else None

    # files
    (folder / "design.json").write_text(json.dumps({"design": args, "parts": [p.__dict__ for p in d.parts], "info": {
        k: v for k, v in d.info.items() if k != "hardware"}, "hardware": qty}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    with (folder / "cut-list.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["Part", "Name", "Qty", "Length mm", "Width mm", "Thickness mm", "Material", "Edge banding", "Grain fixed"])
        for p in d.parts:
            w.writerow([p.key, p.name, p.qty, mm(p.length), mm(p.width), mm(p.thick), p.material, p.band, "yes" if p.grain else ""])
    made.append(folder / "cut-list.csv")
    with (folder / "hardware.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["Item", "Name", "Store code", "Qty", "Unit", f"Price {cur}", f"Sum {cur}"])
        w.writerows(csv_rows)
    made.append(folder / "hardware.csv")

    drawing = shop_drawing(d)
    made += drawing.save(folder, "shop-drawing", dpi=150)
    pdf([drawing], folder / "shop-drawing.pdf", dpi=200)
    made.append(folder / "shop-drawing.pdf")
    sk = sketch(d)
    made += sk.save(folder, "sketch", dpi=110, rough=True, kinds=("png", "excalidraw"))
    cuts = cut_pages(d, sheets_board, sheets_back, (bw, bh, kerf), cur, prices, hw_rows, total_r, missing)
    stp = step_pages(d)
    cuts[1].save(folder, "nesting", dpi=110, kinds=("png",)) if len(cuts) > 1 else None
    if len(cuts) > 1:
        made.append(folder / "nesting.png")
    stp[0].save(folder, "build-steps", dpi=110, kinds=("png",))
    made.append(folder / "build-steps.png")
    pdf([drawing] + cuts + stp + [sk], folder / "workshop-pack.pdf", dpi=170)
    made.append(folder / "workshop-pack.pdf")

    # 3D files
    boxes = [b for p in d.parts for b in p.boxes]
    (folder / "model.stl").write_bytes(stl_bytes(boxes, 1.0, d.name))
    made.append(folder / "model.stl")
    bed = [_f(x, 220) for x in str(printer or wcfg.get("printer") or "220x220x250").lower().split("x")][:3]
    bed += [220] * (3 - len(bed))
    size = (d.width, d.depth, d.height)
    want = 1 / max(1.0, _f(print_scale, 5)) if print_scale else 1 / 5
    fit = min(0.9 * b / s for b, s in zip(sorted(bed[:2], reverse=True) + [bed[2]], sorted(size[:2], reverse=True) + [size[2]]))
    scale = min(want, fit)
    ratio = round(1 / scale, 1)
    pname = f"print-1to{mm(ratio)}.stl"
    (folder / pname).write_bytes(stl_bytes(print_boxes(boxes, scale), scale, d.name + " print"))
    made.append(folder / pname)
    notes_out = []
    if cad:
        from . import cad as cadmod

        fc = cadmod.freecad_exe(ctx.cfg)
        if fc:
            log = _run_cad(fc, [], freecad_script(d), folder, "make_step.py", 300)
            if _wait_for([folder / "model.step", folder / "model.FCStd"], 5 if "Traceback" in log else 90, ctx.stopped):
                made += [folder / "model.step", folder / "model.FCStd"]
            else:
                notes_out.append("FreeCAD couldn't write the STEP file: " + " ".join(log.split())[-200:])
        else:
            notes_out.append("No STEP file: FreeCAD isn't installed.")
        bl = cadmod.blender_exe(ctx.cfg)
        if bl:
            blog = _run_cad(bl, ["--background", "--factory-startup", "--python"], blender_script(d), folder, "render.py", 600)
            if _wait_for([folder / "render.png", folder / "model.blend"], 5 if "Traceback" in blog else 150, ctx.stopped):
                made += [folder / "render.png", folder / "model.blend"]
            elif (folder / "render.png").exists():
                made.append(folder / "render.png")
        _tidy(folder)
    try:
        from PIL import Image

        from .pictures import picture

        with Image.open(folder / "shop-drawing.png") as img:
            ctx.image = picture(img)
    except Exception:
        pass

    i = d.info
    parts_txt = "; ".join(f"{p.key} {p.name} x{p.qty} {mm(p.length)}x{mm(p.width)}x{mm(p.thick)}" for p in d.parts)
    price_txt = (f"Materials and hardware: {total_r:.2f} {cur}" + (f" (no price yet for {len(missing)} item(s): {', '.join(missing)})" if missing else "")
                 if total_r is not None else "No prices yet: add them in Apps > Workshop > Prices (workshop_prices).")
    return (f"Workshop job '{d.name}': {mm(d.width)} x {mm(d.height)} x {mm(d.depth)} mm (W x H x D), {mm(d.thickness)} mm board, "
            f"{d.shelves} shelf/shelves, {d.doors} door(s), base {d.base}{', wall-hung' if d.mount == 'wall' else ''}.\n"
            f"Parts: {parts_txt}.\n"
            f"Boards: {len(sheets_board)} sheet(s) {mm(bw)}x{mm(bh)}" + (f" + {len(sheets_back)} HDF" if sheets_back else "")
            + f"; edge banding {i['band_total']:.1f} m. {price_txt}.\n"
            f"Print model at 1:{mm(ratio)} fits a {mm(bed[0])}x{mm(bed[1])}x{mm(bed[2])} mm printer (thin parts thickened to 1.2 mm).\n"
            + (" ".join(notes_out) + "\n" if notes_out else "")
            + f"Files in {folder}:\n" + "\n".join(str(p) for p in made if p.exists())
            + "\nThe shop drawing is attached: check it matches what was asked.")


def register(reg: Registry) -> None:
    n = {"type": "number"}
    reg.add(Tool("workshop", "Design furniture from a plain request and make the whole job: an A3 shop drawing with every "
                 "dimension (PDF/PNG/SVG), a whiteboard sketch (Excalidraw), a cut list with the parts nested on full boards, "
                 "a hardware list (screws, hinges, shelf pins, feet, edge banding) priced from his own price list, illustrated "
                 "build steps, an STL (full size + scaled to fit his 3D printer) and a STEP file (via FreeCAD). Sizes in mm, "
                 "OVERALL width x height x depth. Default: 600 x 450 x 300, 18 mm board. kind: cabinet (doors), shelf (open "
                 "shelf unit/bookcase) or box. Leave anything he didn't say out: good defaults are picked.",
                 params([], kind={"type": "string", "enum": ["cabinet", "shelf", "box"]}, name={"type": "string"},
                        width=n, height=n, depth=n, thickness=n, shelves={"type": "integer"}, doors={"type": "integer"},
                        back={"type": "boolean"}, base={"type": "string", "enum": ["none", "feet", "plinth"]},
                        joinery={"type": "string", "enum": ["confirmat", "screws", "dowels"]},
                        mount={"type": "string", "enum": ["floor", "wall"]}, handles={"type": "boolean"},
                        grain={"type": "boolean", "description": "wood-look board: parts may not be turned on the sheet"},
                        material={"type": "string"}, notes={"type": "string"},
                        printer={"type": "string", "description": "3D printer bed, e.g. 220x220x250"},
                        print_scale={"type": "number", "description": "5 means 1:5"}),
                 workshop, describe=lambda a: f"Workshop: {a.get('name') or a.get('kind') or 'cabinet'} "
                 f"{mm(_f(a.get('width'), 600))} x {mm(_f(a.get('height'), 450))} x {mm(_f(a.get('depth'), 300))} mm"))
    reg.add(Tool("workshop_prices", "Show or change the Workshop price list (his store's prices for boards, edge banding, "
                 "screws, hinges...). set: {item: price} or {item: {price, name, code}}. Items: " + ", ".join(CATALOG) + ".",
                 params([], set={"type": "object"}, currency={"type": "string"}), workshop_prices,
                 describe=lambda a: "Change Workshop prices" if a.get("set") else "Show Workshop prices"))
