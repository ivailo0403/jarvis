"""The deterministic photo recolour tool (numpy/PIL, no graphics card): mask path, colour-range path,
and that it leaves everything outside the selection alone."""

from __future__ import annotations

import base64
import io
from pathlib import Path

import numpy as np
from PIL import Image

from jarvis.config import DEFAULTS
from jarvis.tools import ToolContext
from jarvis.tools import recolour as R


def ctx_for(tmp_path: Path) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return ToolContext(workspace=ws, allowed_roots=[ws, tmp_path], data_dir=tmp_path / "data", cfg=DEFAULTS)


def scene(tmp_path: Path) -> Path:
    """A red block (the 'cabinet') top-left and a blue block bottom-right, on white."""
    img = np.full((200, 200, 3), 240, np.uint8)
    img[20:90, 20:90] = (180, 40, 40)      # red cabinet
    img[120:180, 120:180] = (40, 60, 190)  # blue thing (must stay blue)
    p = tmp_path / "scene.png"
    Image.fromarray(img, "RGB").save(p)
    return p


def mean_hue(path: str, box: tuple[int, int, int, int]) -> float:
    x0, y0, x1, y1 = box
    hsv = np.asarray(Image.open(path).convert("HSV"))[y0:y1, x0:x1, 0]
    return float(hsv.mean())  # 0..255, where green is ~85 and blue ~160


def newest(ws: Path) -> str:
    return str(sorted((ws / "pictures").glob("*.png"))[-1])


def test_recolour_by_colour_range_changes_only_that_colour(tmp_path):
    ctx = ctx_for(tmp_path)
    out = R.recolour(ctx, "green", source=str(scene(tmp_path)), from_colour="red")
    assert "Recoloured" in out and ctx.image
    result = newest(ctx.workspace)
    assert 60 < mean_hue(result, (20, 20, 90, 90)) < 110   # the red cabinet is now green
    assert 140 < mean_hue(result, (120, 120, 180, 180)) < 180  # the blue thing stayed blue


def test_recolour_by_mask_touches_only_the_masked_area(tmp_path):
    ctx = ctx_for(tmp_path)
    src = scene(tmp_path)
    mask = np.zeros((200, 200), np.uint8)
    mask[20:90, 20:90] = 255  # only over the red cabinet
    mp = tmp_path / "mask.png"
    Image.fromarray(mask, "L").save(mp)
    out = R.recolour(ctx, "navy", source=str(src), mask=str(mp), feather=0)
    assert "Recoloured" in out
    result = newest(ctx.workspace)
    # the cabinet is now a blue/navy hue; the blue block (outside the mask) is unchanged
    assert 140 < mean_hue(result, (25, 25, 85, 85)) < 185
    before = mean_hue(str(src), (120, 120, 180, 180))
    after = mean_hue(result, (120, 120, 180, 180))
    assert abs(before - after) < 3


def test_recolour_uses_the_photo_attached_in_chat(tmp_path):
    ctx = ctx_for(tmp_path)
    buf = io.BytesIO()
    img = np.full((120, 120, 3), 240, np.uint8)
    img[10:60, 10:60] = (190, 40, 40)
    Image.fromarray(img, "RGB").save(buf, "JPEG")
    ctx.last_photo = {"media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode()}
    out = R.recolour(ctx, "teal", from_colour="red")
    assert "Recoloured" in out and ctx.image


def test_recolour_handles_hex_and_furniture_names(tmp_path):
    ctx = ctx_for(tmp_path)
    src = str(scene(tmp_path))
    assert "Recoloured" in R.recolour(ctx, "#1f5130", source=src, from_colour="red")
    assert "Recoloured" in R.recolour(ctx, "walnut", source=src, from_colour="red")


def test_recolour_unknown_colour_and_no_selection_are_explained(tmp_path):
    ctx = ctx_for(tmp_path)
    src = str(scene(tmp_path))
    assert "don't know the colour" in R.recolour(ctx, "flubber", source=src, from_colour="red")
    assert "which part" in R.recolour(ctx, "green", source=src).lower()


def test_recolour_reports_when_nothing_matches(tmp_path):
    ctx = ctx_for(tmp_path)
    # a plain white image: there are no purple pixels to select
    white = tmp_path / "white.png"
    Image.new("RGB", (100, 100), (245, 245, 245)).save(white)
    out = R.recolour(ctx, "green", source=str(white), from_colour="purple")
    assert "couldn't find" in out.lower()


def test_recolour_without_a_photo_asks_for_one(tmp_path):
    out = R.recolour(ctx_for(tmp_path), "green", from_colour="red")
    assert "no photo" in out.lower()
