"""A small 2D drawing sheet in millimetres, written out three ways: SVG (vector), a picture (PNG, and PDF pages
made from pictures, so Cyrillic text prints right) and an Excalidraw whiteboard file.

The Workshop's shop drawings, cut-list nesting, build-step pictures and whiteboard sketches are all drawn on
a Sheet, and so are the sketches the `sketch` tool makes. Coordinates: x to the right, y down, like paper.
"""

from __future__ import annotations

import json
import math
import os
import random
import time
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

# Fonts with Cyrillic, first found wins. "hand" is for the whiteboard look.
FONTS = {
    "plain": [r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\segoeui.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "/usr/share/fonts/dejavu/DejaVuSans.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf"],
    "bold": [r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\segoeuib.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
             "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"],
    "hand": [r"C:\Windows\Fonts\segoepr.ttf", r"C:\Windows\Fonts\comic.ttf", r"C:\Windows\Fonts\segoesc.ttf",
             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
}
_FONT_CACHE: dict[tuple[str, int], Any] = {}


def font(kind: str, px: int):
    from PIL import ImageFont

    px = max(6, int(px))
    key = (kind, px)
    if key not in _FONT_CACHE:
        f = None
        for path in FONTS.get(kind, FONTS["plain"]) + FONTS["plain"]:
            if os.path.isfile(path):
                try:
                    f = ImageFont.truetype(path, px)
                    break
                except OSError:
                    continue
        if f is None:
            try:
                f = ImageFont.load_default(px)
            except TypeError:  # Pillow before 10.1
                f = ImageFont.load_default()
        _FONT_CACHE[key] = f
    return _FONT_CACHE[key]


class Sheet:
    def __init__(self, w: float, h: float, title: str = "") -> None:
        self.w, self.h, self.title = float(w), float(h), title
        self.ops: list[tuple[str, dict]] = []

    # ---- drawing ------------------------------------------------------------------------------
    def line(self, x1, y1, x2, y2, width=0.35, color="#000000", dash=None):
        self.ops.append(("line", dict(pts=[(x1, y1), (x2, y2)], width=width, color=color, dash=dash, fill=None, closed=False)))

    def poly(self, pts, width=0.35, color="#000000", fill=None, closed=True, dash=None):
        self.ops.append(("line", dict(pts=[tuple(p) for p in pts], width=width, color=color, dash=dash, fill=fill, closed=closed)))

    def rect(self, x, y, w, h, width=0.35, color="#000000", fill=None, dash=None):
        self.ops.append(("rect", dict(x=x, y=y, w=w, h=h, width=width, color=color, fill=fill, dash=dash)))

    def circle(self, cx, cy, r, width=0.35, color="#000000", fill=None):
        self.ops.append(("circle", dict(cx=cx, cy=cy, r=r, width=width, color=color, fill=fill)))

    def text(self, x, y, s, size=3.5, color="#000000", anchor="start", bold=False, vertical=False, hand=False):
        """Text centred on y (vertically); anchor start/middle/end on x. vertical: read from the bottom up."""
        self.ops.append(("text", dict(x=x, y=y, s=str(s), size=size, color=color, anchor=anchor, bold=bold,
                                      vertical=vertical, hand=hand)))

    def arrow(self, x1, y1, x2, y2, width=0.35, color="#000000", head=2.5, both=False):
        self.line(x1, y1, x2, y2, width, color)
        for (ax, ay, bx, by) in ([(x1, y1, x2, y2)] + ([(x2, y2, x1, y1)] if both else [])):
            ang = math.atan2(by - ay, bx - ax)
            p1 = (bx - head * math.cos(ang - 0.35), by - head * math.sin(ang - 0.35))
            p2 = (bx - head * math.cos(ang + 0.35), by - head * math.sin(ang + 0.35))
            self.poly([(bx, by), p1, p2], width=width * 0.5, color=color, fill=color)

    def dim_h(self, x1, x2, y, ref_y, label, size=3.0, color="#1a1a1a"):
        """A horizontal dimension between x1 and x2, drawn at height y, with extension lines from ref_y."""
        gap = 1.0 if y < ref_y else -1.0
        over = -1.5 if y < ref_y else 1.5
        for x in (x1, x2):
            self.line(x, ref_y - gap, x, y + over, 0.18, color)
        self.arrow(x1, y, x2, y, 0.25, color, head=min(2.2, abs(x2 - x1) / 3), both=True)
        self.text((x1 + x2) / 2, y - size * 0.75, label, size, color, "middle")

    def dim_v(self, y1, y2, x, ref_x, label, size=3.0, color="#1a1a1a"):
        gap = 1.0 if x < ref_x else -1.0
        over = -1.5 if x < ref_x else 1.5
        for y in (y1, y2):
            self.line(ref_x - gap, y, x + over, y, 0.18, color)
        self.arrow(x, y1, x, y2, 0.25, color, head=min(2.2, abs(y2 - y1) / 3), both=True)
        self.text(x - size * 0.75, (y1 + y2) / 2, label, size, color, "middle", vertical=True)

    def table(self, x, y, cols: list[tuple[str, float, str]], rows: list[list[Any]], size=2.8, row_h=5.0, head_fill="#e8e8e8"):
        """A ruled table. cols: (heading, width mm, align l/r/c). Returns the y below it."""
        total = sum(c[1] for c in cols)
        self.rect(x, y, total, row_h, 0.25, fill=head_fill)
        cx = x
        for name, w, al in cols:
            self.text(cx + 1.2, y + row_h / 2, name, size, bold=True)
            cx += w
        yy = y + row_h
        for r in rows:
            self.rect(x, yy, total, row_h, 0.18)
            cx = x
            for (name, w, al), v in zip(cols, r):
                if al == "r":
                    self.text(cx + w - 1.2, yy + row_h / 2, v, size, anchor="end")
                elif al == "c":
                    self.text(cx + w / 2, yy + row_h / 2, v, size, anchor="middle")
                else:
                    self.text(cx + 1.2, yy + row_h / 2, v, size)
                cx += w
            yy += row_h
        cx = x
        for name, w, al in cols[:-1]:
            cx += w
            self.line(cx, y, cx, yy, 0.18)
        return yy

    def wrap(self, x, y, text, width_mm, size=3.0, line_h=None, **kw) -> float:
        """Text broken into lines that fit width_mm (roughly: 0.52 x size per character). Returns the y below."""
        line_h = line_h or size * 1.45
        per = max(10, int(width_mm / (size * 0.56)))
        for para in str(text).split("\n"):
            words, cur = para.split(), ""
            for w in words:
                if len(cur) + len(w) + 1 > per and cur:
                    self.text(x, y, cur, size, **kw)
                    y += line_h
                    cur = w
                else:
                    cur = (cur + " " + w).strip()
            self.text(x, y, cur, size, **kw)
            y += line_h
        return y

    # ---- SVG ------------------------------------------------------------------------------------
    def svg(self) -> str:
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w:g}mm" height="{self.h:g}mm" '
               f'viewBox="0 0 {self.w:g} {self.h:g}" font-family="Arial, DejaVu Sans, sans-serif">',
               f'<rect width="{self.w:g}" height="{self.h:g}" fill="#ffffff"/>']
        for kind, o in self.ops:
            if kind in ("line", "rect", "circle"):
                dash = f' stroke-dasharray="{" ".join(f"{d:g}" for d in o["dash"])}"' if o.get("dash") else ""
                fill = o.get("fill") or "none"
                common = f'stroke="{o["color"]}" stroke-width="{o["width"]:g}" fill="{fill}"{dash}'
            if kind == "line":
                pts = " ".join(f"{x:.2f},{y:.2f}" for x, y in o["pts"])
                tag = "polygon" if o["closed"] else "polyline"
                out.append(f'<{tag} points="{pts}" {common} stroke-linejoin="round"/>')
            elif kind == "rect":
                out.append(f'<rect x="{o["x"]:.2f}" y="{o["y"]:.2f}" width="{o["w"]:.2f}" height="{o["h"]:.2f}" {common}/>')
            elif kind == "circle":
                out.append(f'<circle cx="{o["cx"]:.2f}" cy="{o["cy"]:.2f}" r="{o["r"]:.2f}" {common}/>')
            elif kind == "text":
                weight = ' font-weight="bold"' if o["bold"] else ""
                fam = ' font-family="Segoe Print, Comic Sans MS, cursive"' if o["hand"] else ""
                rot = f' transform="rotate(-90 {o["x"]:.2f} {o["y"]:.2f})"' if o["vertical"] else ""
                out.append(f'<text x="{o["x"]:.2f}" y="{o["y"]:.2f}" font-size="{o["size"]:g}" fill="{o["color"]}" '
                           f'text-anchor="{o["anchor"]}" dominant-baseline="central"{weight}{fam}{rot}>{escape(o["s"])}</text>')
        out.append("</svg>")
        return "\n".join(out)

    # ---- picture --------------------------------------------------------------------------------
    def png(self, dpi: float = 150, rough: bool = False, seed: int = 7):
        """The sheet as a Pillow picture. rough=True: wobbly double strokes, like a pen on a whiteboard."""
        from PIL import Image, ImageDraw

        k = dpi / 25.4
        img = Image.new("RGB", (max(1, round(self.w * k)), max(1, round(self.h * k))), "white")
        d = ImageDraw.Draw(img)
        rnd = random.Random(seed)

        def P(x, y):
            return (x * k, y * k)

        def wob(pts, amp):
            return [(x + rnd.uniform(-amp, amp), y + rnd.uniform(-amp, amp)) for x, y in pts]

        def stroke(pts, color, width, dash, closed):
            pts = list(pts) + ([pts[0]] if closed else [])
            wpx = max(1, round(width * k))
            if dash:
                on, off = dash[0] * k, (dash[1] if len(dash) > 1 else dash[0]) * k
                for a, b in zip(pts, pts[1:]):
                    ax, ay = P(*a)
                    bx, by = P(*b)
                    L = math.hypot(bx - ax, by - ay)
                    t = 0.0
                    while t < L:
                        t2 = min(L, t + on)
                        d.line([(ax + (bx - ax) * t / L, ay + (by - ay) * t / L), (ax + (bx - ax) * t2 / L, ay + (by - ay) * t2 / L)],
                               fill=color, width=wpx)
                        t = t2 + off
                return
            if rough:
                amp = max(0.25, min(1.2, width * 1.5))
                for _ in range(2):
                    seg = []
                    for a, b in zip(pts, pts[1:]):  # bend each side a little in its middle
                        mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
                        seg += wob([a, (mx, my)], amp)
                    seg += wob([pts[-1]], amp)
                    d.line([P(*p) for p in seg], fill=color, width=wpx, joint="curve")
                return
            d.line([P(*p) for p in pts], fill=color, width=wpx, joint="curve")

        for kind, o in self.ops:
            if kind == "line":
                if o["fill"] and len(o["pts"]) >= 3:
                    d.polygon([P(*p) for p in o["pts"]], fill=o["fill"])
                if o["width"] > 0 and (o["color"] != o["fill"] or not o["fill"]):
                    stroke(o["pts"], o["color"], o["width"], o["dash"], o["closed"])
                elif o["fill"] and not rough:
                    d.polygon([P(*p) for p in o["pts"]], fill=o["fill"], outline=o["color"])
            elif kind == "rect":
                pts = [(o["x"], o["y"]), (o["x"] + o["w"], o["y"]), (o["x"] + o["w"], o["y"] + o["h"]), (o["x"], o["y"] + o["h"])]
                if o["fill"]:
                    d.rectangle([P(o["x"], o["y"]), P(o["x"] + o["w"], o["y"] + o["h"])], fill=o["fill"])
                if o["width"] > 0:
                    stroke(pts, o["color"], o["width"], o["dash"], True)
            elif kind == "circle":
                box = [P(o["cx"] - o["r"], o["cy"] - o["r"]), P(o["cx"] + o["r"], o["cy"] + o["r"])]
                d.ellipse(box, fill=o["fill"], outline=o["color"], width=max(1, round(o["width"] * k)))
            elif kind == "text":
                f = font("hand" if (o["hand"] or rough) else ("bold" if o["bold"] else "plain"), o["size"] * k * 1.05)
                anchor = {"start": "lm", "middle": "mm", "end": "rm"}[o["anchor"]]
                if o["vertical"]:
                    tw = int(d.textlength(o["s"], font=f)) + 4
                    th = int(o["size"] * k * 1.6) + 4
                    tile = Image.new("RGBA", (tw, th), (255, 255, 255, 0))
                    ImageDraw.Draw(tile).text((tw / 2, th / 2), o["s"], fill=o["color"], font=f, anchor="mm")
                    tile = tile.rotate(90, expand=True)
                    x, y = P(o["x"], o["y"])
                    img.paste(tile, (round(x - tile.width / 2), round(y - tile.height / 2)), tile)
                else:
                    try:
                        d.text(P(o["x"], o["y"]), o["s"], fill=o["color"], font=f, anchor=anchor)
                    except ValueError:  # a bitmap font can't anchor
                        d.text(P(o["x"], o["y"]), o["s"], fill=o["color"], font=f)
        return img

    # ---- Excalidraw -------------------------------------------------------------------------------
    def excalidraw(self, px_per_mm: float = 3.0, seed: int = 11) -> dict:
        """The sheet as an Excalidraw scene (hand-drawn look). Open it at excalidraw.com or a local Excalidraw."""
        rnd = random.Random(seed)
        now = int(time.time() * 1000)
        els: list[dict] = []

        def base(kind, x, y, w, h, color, fill=None, width=0.35, dash=None):
            el = {"id": f"j{len(els):04d}{rnd.randrange(16 ** 6):06x}", "type": kind, "x": x * px_per_mm, "y": y * px_per_mm,
                  "width": w * px_per_mm, "height": h * px_per_mm, "angle": 0, "strokeColor": color,
                  "backgroundColor": fill or "transparent", "fillStyle": "hachure" if fill else "solid",
                  "strokeWidth": 1 if width < 0.3 else (2 if width < 0.6 else 4), "strokeStyle": "dashed" if dash else "solid",
                  "roughness": 1, "opacity": 100, "groupIds": [], "frameId": None, "roundness": None,
                  "seed": rnd.randrange(1, 2 ** 31), "version": 1, "versionNonce": rnd.randrange(1, 2 ** 31), "isDeleted": False,
                  "boundElements": None, "updated": now, "link": None, "locked": False}
            els.append(el)
            return el

        for kind, o in self.ops:
            if kind == "rect":
                base("rectangle", o["x"], o["y"], o["w"], o["h"], o["color"], o["fill"], o["width"], o["dash"])
            elif kind == "circle":
                base("ellipse", o["cx"] - o["r"], o["cy"] - o["r"], 2 * o["r"], 2 * o["r"], o["color"], o["fill"], o["width"])
            elif kind == "line":
                pts = list(o["pts"]) + ([o["pts"][0]] if o["closed"] else [])
                x0, y0 = pts[0]
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                el = base("line", x0, y0, max(xs) - min(xs), max(ys) - min(ys), o["color"], o["fill"] if o["closed"] else None,
                          o["width"], o["dash"])
                el.update(points=[[(x - x0) * px_per_mm, (y - y0) * px_per_mm] for x, y in pts], lastCommittedPoint=None,
                          startBinding=None, endBinding=None, startArrowhead=None, endArrowhead=None)
            elif kind == "text":
                fs = o["size"] * px_per_mm * 1.15
                tw = len(o["s"]) * fs * 0.55
                x = o["x"] * px_per_mm - {"start": 0, "middle": tw / 2, "end": tw}[o["anchor"]]
                y = o["y"] * px_per_mm - fs * 0.62
                el = base("text", 0, 0, 0, 0, o["color"])
                el.update(x=x, y=y, width=tw, height=fs * 1.25, text=o["s"], originalText=o["s"], fontSize=fs, fontFamily=1,
                          textAlign={"start": "left", "middle": "center", "end": "right"}[o["anchor"]], verticalAlign="middle",
                          containerId=None, autoResize=True, lineHeight=1.25)
                if o["vertical"]:
                    el["angle"] = -math.pi / 2
                    el["x"], el["y"] = o["x"] * px_per_mm - tw / 2, o["y"] * px_per_mm - fs * 0.62
        return {"type": "excalidraw", "version": 2, "source": "https://github.com/ivailo0403/jarvis", "elements": els,
                "appState": {"viewBackgroundColor": "#ffffff", "gridSize": None}, "files": {}}

    def save(self, folder: Path, stem: str, dpi: float = 150, rough: bool = False, kinds=("svg", "png")) -> list[Path]:
        out = []
        if "svg" in kinds:
            p = folder / f"{stem}.svg"
            p.write_text(self.svg(), encoding="utf-8")
            out.append(p)
        if "png" in kinds:
            p = folder / f"{stem}.png"
            self.png(dpi, rough).save(p, optimize=True)
            out.append(p)
        if "excalidraw" in kinds:
            p = folder / f"{stem}.excalidraw"
            p.write_text(json.dumps(self.excalidraw(), ensure_ascii=False), encoding="utf-8")
            out.append(p)
        return out


def pdf(pages: list[Sheet], path: Path, dpi: float = 200) -> Path:
    """Sheets as one PDF (each page a picture at dpi, so any language prints right)."""
    imgs = [s.png(dpi) for s in pages]
    imgs[0].save(path, "PDF", resolution=dpi, save_all=True, append_images=imgs[1:])
    return path
