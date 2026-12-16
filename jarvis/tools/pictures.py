"""Pictures that tools hand to the brain (screenshots, browser page views).

A tool that takes one stores it in `ctx.image`; the agent attaches it to that tool's result, and a
brain that can see (Claude, or a local model started with its vision part) gets the picture itself.
Pictures are scaled down to at most 1280 px wide and sent as JPEG: plenty to read a screen, and
about 1,500 tokens on Claude instead of four times that.
"""

from __future__ import annotations

import base64
import io

LONGEST = 1280


def picture(img, longest: int = LONGEST, quality: int = 72) -> dict:
    """A PIL image as {media_type, data (base64), width, height, scale} ready for a brain."""
    from PIL import Image

    w, h = img.size
    scale = min(1.0, longest / max(w, h))
    if scale < 1.0:
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality, optimize=True)
    return {"media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode("ascii"),
            "width": img.width, "height": img.height, "scale": round(1.0 / scale, 4)}


def from_bytes(data: bytes, longest: int = LONGEST) -> dict:
    from PIL import Image

    return picture(Image.open(io.BytesIO(data)), longest)


def scale_note(pic: dict) -> str:
    if pic.get("scale", 1.0) == 1.0:
        return "The picture is attached, at full size."
    return (f"The picture is attached at {pic['width']}x{pic['height']}: multiply a point's x and y in it by "
            f"{pic['scale']:g} to get screen coordinates for mouse_click.")
