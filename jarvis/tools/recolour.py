"""Recolour part of a photo without redrawing it — keep the shape, grain and shadows, change only the colour.

Deterministic (Pillow + numpy), no graphics card, instant. This is the right tool for "show this cabinet
in green": whole-image img2img on the fast local model (edit_picture) either barely moves a strong colour
or redraws the whole room. Here only the chosen pixels change hue; every edge, drawer, highlight and shadow
stays exactly where it was.

Where to change comes from either:
  - a mask image (white = change) — the dashboard's brush makes one and sends it, or give a file path; or
  - a colour range (`from_colour`): pick the pixels near one colour, e.g. the red cabinet. Quick, from chat,
    but it recolours every matching pixel, so it's best when the thing is one distinct colour.
"""

from __future__ import annotations

import base64
import colorsys
import io
import time
from pathlib import Path

from .registry import Registry, Tool, ToolContext, params

LONGEST = 1600  # cap the long side so a big photo stays quick and small

# Names Pillow's ImageColor doesn't know, aimed at furniture and walls.
EXTRA = {
    "oak": "#c8a06a", "light oak": "#d8bd92", "walnut": "#5b3a29", "dark walnut": "#432a1e",
    "teak": "#9c6b3f", "mahogany": "#6f2a1d", "pine": "#d7b989", "wenge": "#3b2f2a",
    "cream": "#f3ead3", "beige": "#d8c6a5", "charcoal": "#36393b", "anthracite": "#303436",
    "graphite": "#3a3d40", "sand": "#d9c8a0", "taupe": "#8b8178", "terracotta": "#c66b4a",
    "forest green": "#1f5130", "dark green": "#1f5130", "bottle green": "#13412a",
    "navy": "#1f2d5a", "petrol": "#1b5566", "mustard": "#c9960c", "burgundy": "#5c1a24",
    "ivory": "#f6f1e0", "ash": "#cfc6b8",
}


def _target_hsv(colour: str) -> tuple[float, float, float] | None:
    """A colour name or #hex to (hue, sat, val), each 0..1. None if it can't be read."""
    from PIL import ImageColor

    s = (colour or "").strip().lower()
    try:
        r, g, b = ImageColor.getrgb(EXTRA.get(s, colour))[:3]
    except (ValueError, AttributeError):
        return None
    return colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)


def _load_source(ctx: ToolContext, source: str):
    """The photo to recolour: a file path if given, else the one attached in chat. (image, error)."""
    from PIL import Image

    if source:
        p = ctx.resolve(source)
        if not ctx.inside_roots(p) or not p.exists():
            return None, f"ERROR: I can't find that image on this PC: {source}"
        try:
            return Image.open(p).convert("RGB"), ""
        except Exception as e:  # noqa: BLE001 - PIL raises various types for a bad image
            return None, f"ERROR: couldn't open that image: {type(e).__name__}: {e}"
    if ctx.last_photo:
        try:
            return Image.open(io.BytesIO(base64.b64decode(ctx.last_photo["data"]))).convert("RGB"), ""
        except Exception as e:  # noqa: BLE001
            return None, f"ERROR: couldn't read the attached photo: {type(e).__name__}: {e}"
    return None, ("There's no photo to recolour. Attach one in chat (the Photo button) or give a file path, "
                  "or use Change a photo's colour on the dashboard to brush the area.")


def _mask_from_file(ctx: ToolContext, mask: str, size: tuple[int, int]):
    """A white-on-black (or alpha) mask image → a 0..1 float array at the photo's size. (array, error)."""
    import numpy as np
    from PIL import Image

    p = ctx.resolve(mask)
    if not ctx.inside_roots(p) or not p.exists():
        return None, f"ERROR: I can't find that mask image: {mask}"
    try:
        m = Image.open(p)
    except Exception as e:  # noqa: BLE001
        return None, f"ERROR: couldn't open the mask: {type(e).__name__}: {e}"
    m = (m.getchannel("A") if m.mode in ("RGBA", "LA") else m.convert("L")).resize(size, Image.BILINEAR)
    return np.asarray(m, dtype=np.float32) / 255.0, ""


def _mask_from_colour(hsv: "object", from_hsv: tuple[float, float, float], tol_deg: float):
    """Pick the pixels near one colour: hue within tol (wrapping), and coloured enough to not be grey."""
    import numpy as np

    h, s, v = hsv[..., 0] / 255.0, hsv[..., 1] / 255.0, hsv[..., 2] / 255.0
    fh, fs, _ = from_hsv
    dh = np.abs(h - fh)
    dh = np.minimum(dh, 1.0 - dh)  # hue is a circle: red at 0.0 is next to 1.0
    near = dh <= (tol_deg / 360.0)
    coloured = s >= max(0.12, fs * 0.35)  # skip near-greys so a white wall isn't caught
    lit = v >= 0.06  # skip near-black
    return (near & coloured & lit).astype(np.float32)


def recolour(ctx: ToolContext, colour: str, source: str = "", mask: str = "", from_colour: str = "",
             tolerance: float = 28, feather: int = 3, strength: float = 1.0) -> str:
    """Change the colour of part of a photo, keeping its shape and shading. colour = the new colour
    (a name like 'dark green'/'navy'/'oak' or #hex). Give a mask image, or from_colour to pick a
    colour to change (e.g. 'red'). source = a file path, else the photo attached in chat."""
    import numpy as np
    from PIL import Image, ImageFilter

    from .pictures import picture

    target = _target_hsv(colour)
    if target is None:
        return f"I don't know the colour '{colour}'. Give a name like 'dark green', 'navy', 'oak', or a #hex code."
    img, err = _load_source(ctx, source)
    if err:
        return err

    w, h = img.size
    scale = min(1.0, LONGEST / max(w, h))
    if scale < 1.0:
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
    w, h = img.size
    hsv = np.asarray(img.convert("HSV"), dtype=np.float32)  # H,S,V each 0..255

    if mask:
        m, err = _mask_from_file(ctx, mask, (w, h))
        if err:
            return err
        where = "the area you brushed"
    elif from_colour:
        src_hsv = _target_hsv(from_colour)
        if src_hsv is None:
            return f"I don't know the colour '{from_colour}' to change. Try a plain name like 'red' or 'blue'."
        m = _mask_from_colour(hsv, src_hsv, float(tolerance))
        where = f"the {from_colour} parts"
    else:
        return ("Tell me which part to recolour: say the colour to change (e.g. change the red cabinet to "
                "green) or brush the area on the dashboard's Change a photo's colour tool.")

    covered = float(m.mean())
    if covered < 0.0005:  # essentially nothing selected
        return (f"I couldn't find {where} to recolour. If you picked a colour, widen it or name a different "
                f"one; or brush the area on the dashboard.")
    if feather and feather > 0:  # soften the edge so the new colour blends in
        mimg = Image.fromarray((m * 255).astype(np.uint8), "L").filter(ImageFilter.GaussianBlur(float(feather)))
        m = np.asarray(mimg, dtype=np.float32) / 255.0

    ht, st, vt = target
    V = hsv[..., 2]
    mean_v = float((V * m).sum() / max(m.sum(), 1.0)) / 255.0 or 0.5
    k = float(np.clip(vt / max(mean_v, 0.02), 0.5, 1.6))  # nudge brightness toward the target (dark green vs green)

    new = hsv.copy()
    new[..., 0] = ht * 255.0            # new hue, everywhere (blended in by the mask next)
    new[..., 1] = st * 255.0            # target saturation (grey objects gain colour; 'white' desaturates)
    new[..., 2] = np.clip(V * k, 0, 255)  # keep the per-pixel brightness pattern → grain and shadows survive
    new_rgb = np.asarray(Image.fromarray(new.astype(np.uint8), "HSV").convert("RGB"), dtype=np.float32)
    orig = np.asarray(img, dtype=np.float32)
    blend = np.clip(m * float(strength), 0.0, 1.0)[..., None]
    out = (orig * (1.0 - blend) + new_rgb * blend).astype(np.uint8)
    result = Image.fromarray(out, "RGB")

    folder = ctx.workspace / "pictures"
    folder.mkdir(parents=True, exist_ok=True)
    name = (colour or "recolour").strip().lower().replace(" ", "-")[:30]
    outp = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-recolour-{name}.png"
    result.save(outp)
    ctx.image = picture(result)
    pct = round(covered * 100)
    return (f"Recoloured {where} to {colour} (about {pct}% of the picture), keeping the shape and shading. "
            f"Saved to {outp} (tell the user this exact folder: {outp.parent}). It is attached so you can check it. "
            f"If it caught too much or too little, brush the area on the dashboard, or adjust the colour range.")


def register(reg: Registry) -> None:
    reg.add(Tool("recolour", "Change the colour of part of a photo WITHOUT redrawing it — the shape, texture, "
                 "drawers and shadows stay exactly the same, only the colour changes. Use this (not edit_picture) "
                 "to recolour one thing, like 'show this cabinet in green'. `colour` is the new colour (a name "
                 "like 'dark green', 'navy', 'oak', 'cream', or a #hex). To say which part: `from_colour` picks "
                 "the pixels of one colour to change (e.g. from_colour='red' to change the red cabinet) — quick, "
                 "best when the thing is one clear colour; or the dashboard's brush sends a `mask`. source = a "
                 "file path, or leave blank to use the photo the user attached in chat. Instant, no graphics card.",
                 params(["colour"], colour={"type": "string"}, source={"type": "string"}, mask={"type": "string"},
                        from_colour={"type": "string"}, tolerance={"type": "number"}, feather={"type": "integer"},
                        strength={"type": "number"}),
                 recolour, describe=lambda a: f"Recolour part of a photo to {a.get('colour', '?')}"))
