"""Workshop: a furniture request becomes drawings, a cut list on boards, a priced hardware list, steps and 3D files."""

from __future__ import annotations

import csv
import json
import struct
from pathlib import Path

import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import ToolContext, build_registry
from jarvis.tools import sheet as SH
from jarvis.tools import workshop as W


@pytest.fixture
def ctx(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    return ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg={**DEFAULTS, "cad": {"freecad": "/nope", "blender": "/nope"}})


def test_defaults_give_the_small_cabinet():
    d = W.build({})
    assert (d.width, d.height, d.depth, d.thickness) == (600, 450, 300, 18)
    names = {p.name: p for p in d.parts}
    assert names["Side"].qty == 2 and names["Side"].length == 450
    # overall depth = door 18 + side + back 3
    assert names["Side"].width == 300 - 18 - 3
    assert names["Top"].length == names["Bottom"].length == 600 - 36
    assert names["Door"].qty == 2 and names["Door"].width == pytest.approx((600 - 9) / 2)
    hw = d.info["hardware"]
    assert hw["hinge"] == 4 and hw["confirmat"] == 8 and hw["shelf_pin"] == 4 * d.shelves and hw["handle"] == 2


def test_every_part_fits_inside_the_overall_size():
    for args in ({}, {"width": 1200, "height": 2000, "depth": 600, "base": "feet", "shelves": 4},
                 {"kind": "shelf", "width": 900, "height": 1800, "depth": 350, "base": "plinth"},
                 {"kind": "box", "width": 400, "height": 200, "depth": 300}, {"mount": "wall", "doors": 1}):
        d = W.build(args)
        for p in d.parts:
            for x, y, z, dx, dy, dz in p.boxes:
                front = -d.thickness if d.doors else 0
                assert 0 <= x and x + dx <= d.width + 1e-6, (args, p.name)
                assert front - 1e-6 <= y and y + dy <= d.depth + front + 1e-6, (args, p.name)
                assert 0 <= z and z + dz <= d.height + 1e-6, (args, p.name)


def test_bad_sizes_are_refused():
    with pytest.raises(ValueError):
        W.build({"width": 600, "height": 200, "depth": 300, "shelves": 6})


def test_nesting_keeps_parts_apart_and_on_the_board():
    pieces = [(f"P{i}", 700, 400, True) for i in range(20)]
    sheets, big = W.nest(pieces, 2800, 2070, kerf=4, trim=10)
    assert not big and sum(len(s["placed"]) for s in sheets) == 20
    for s in sheets:
        rects = s["placed"]
        for lab, x, y, w, h, _ in rects:
            assert x >= 10 and y >= 10 and x + w <= 2790 + 1e-6 and y + h <= 2060 + 1e-6
        for i, a in enumerate(rects):
            for b in rects[i + 1:]:
                apart = a[1] + a[3] + 4 <= b[1] + 1e-6 or b[1] + b[3] + 4 <= a[1] + 1e-6 or \
                    a[2] + a[4] + 4 <= b[2] + 1e-6 or b[2] + b[4] + 4 <= a[2] + 1e-6
                assert apart, (a, b)
    assert len(sheets) == 2  # 20 x 0.28 m2 = 5.6 m2: more than one board (5.8 m2 less trim and kerf) holds


def test_grain_parts_are_not_turned_and_too_big_is_reported():
    sheets, big = W.nest([("A", 2500, 300, False), ("B", 3000, 300, True)], 2800, 2070)
    assert big == ["B"] and not sheets[0]["placed"][0][5]


def test_stl_is_a_valid_binary_file():
    data = W.stl_bytes([(0, 0, 0, 10, 20, 30), (10, 0, 0, 5, 5, 5)], 0.5)
    n = struct.unpack("<I", data[80:84])[0]
    assert n == 24 and len(data) == 84 + 50 * n
    xs = [struct.unpack("<f", data[84 + 50 * i + 12 + 12 * k:84 + 50 * i + 16 + 12 * k])[0] for i in range(n) for k in range(3)]
    assert max(xs) == pytest.approx(7.5)


def test_print_model_thickens_thin_parts_inward():
    boxes = W.print_boxes([(0, 0, 0, 600, 3, 450), (0, 3, 0, 18, 280, 450)], 0.2, 1.2)
    assert boxes[0][4] == pytest.approx(6)  # 3 mm back at 1:5 is 0.6 mm: made 6 mm (1.2 mm printed)


def test_prices_are_his_own_and_nothing_is_guessed(ctx):
    out = W.workshop_prices(ctx, set={"hinge": 2.4, "board": {"price": 58, "code": "B18"}}, currency="BGN")
    assert "Saved" in out and "2.40 BGN/pcs" in out
    assert W.load_prices(ctx)["board"]["code"] == "B18" and W.load_prices(ctx)["edge"]["price"] is None
    assert "ERROR" in W.workshop_prices(ctx, set={"gold": 1})


def test_a_whole_job(ctx):
    W.workshop_prices(ctx, set={"hinge": 2.5, "board": 60, "back": 12, "confirmat": 0.1, "cap": 0.05, "shelf_pin": 0.1,
                                "screw_3_5x16": 0.02, "handle": 3, "screw_m4x25": 0.05, "edge": 0.5})
    out = W.workshop(ctx, name="Шкаф за баня", doors=2, shelves=1)
    assert "ERROR" not in out and "no price yet" not in out
    folder = next((ctx.workspace / "workshop").iterdir())
    for f in ("shop-drawing.pdf", "shop-drawing.png", "shop-drawing.svg", "sketch.excalidraw", "sketch.png", "cut-list.csv",
              "hardware.csv", "nesting.png", "build-steps.png", "workshop-pack.pdf", "model.stl", "print-1to5.stl", "design.json"):
        assert (folder / f).is_file(), f
    assert (folder / "workshop-pack.pdf").read_bytes()[:5] == b"%PDF-"
    rows = list(csv.reader((folder / "hardware.csv").open(encoding="utf-8-sig")))
    total = sum(float(r[6]) for r in rows[1:] if r[6])
    assert f"{total:.2f}" in out
    scene = json.loads((folder / "sketch.excalidraw").read_text(encoding="utf-8"))
    assert scene["type"] == "excalidraw" and len(scene["elements"]) > 10
    assert "Шкаф за баня" in (folder / "shop-drawing.svg").read_text(encoding="utf-8")
    assert ctx.image  # the drawing goes to the brain to check
    assert "No STEP file: FreeCAD isn't installed" in out
    st = W.status(ctx)
    assert st["jobs"][0]["name"] == "Шкаф за баня" and st["jobs"][0]["pack"]


def test_a_print_scale_that_doesnt_fit_is_made_smaller(ctx):
    out = W.workshop(ctx, kind="shelf", width=900, height=1800, depth=350, printer="180x180x180", cad=False)
    assert "Print model at 1:11" in out  # 1800 tall into 180 x 0.9


def test_sheet_writes_svg_picture_and_excalidraw(tmp_path):
    s = SH.Sheet(100, 50)
    s.rect(5, 5, 20, 10, fill="#ffcc00")
    s.dim_h(5, 25, 2, 5, "20")
    s.text(50, 25, "Здравей <&>", 4, vertical=True)
    files = s.save(tmp_path, "t", dpi=60, kinds=("svg", "png", "excalidraw"))
    assert all(f.exists() for f in files)
    assert "&lt;&amp;&gt;" in files[0].read_text(encoding="utf-8")


def test_tools_are_registered_with_their_screen():
    reg = build_registry({})
    assert {"workshop", "workshop_prices"} <= set(reg.tools)
    from jarvis.dashboard import apps

    assert apps.group_of("workshop") == "Workshop" and apps.group_of("upscale") == "Pictures and 3D"


@pytest.mark.skipif(__import__("os").name == "nt", reason="stand-in programs are shell scripts")
def test_cad_launchers_that_return_early_are_waited_for(tmp_path):
    import stat
    import sys

    def fake(name, body):
        p = tmp_path / name
        p.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
        return str(p)

    # like FreeCADCmd / Blender launchers on Windows: hand the work to a child and exit at once
    later = ("import os, sys, subprocess\nout = os.environ['JARVIS_WORKSHOP_OUT']\n"
             "subprocess.Popen([sys.executable, '-c', 'import time, sys; time.sleep(1.5); [open(sys.argv[1] + \"/\" + n, \"wb\").write(b\"x\") for n in sys.argv[2:]]', out] + {names}, start_new_session=True)\n"
             "open(os.path.join(out, '__pycache__'), 'a') if False else os.makedirs(os.path.join(out, '__pycache__'), exist_ok=True)\n")
    fc = fake("freecadcmd", later.format(names="['model.step', 'model.FCStd']"))
    bl = fake("blender", later.format(names="['render.png', 'model.blend']"))
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg={**DEFAULTS, "cad": {"freecad": fc, "blender": bl}})
    out = W.workshop(ctx)
    for name in ("model.step", "model.FCStd", "render.png", "model.blend"):
        assert name in out, name
    folder = next((ws / "workshop").iterdir())
    assert not (folder / "__pycache__").exists()
