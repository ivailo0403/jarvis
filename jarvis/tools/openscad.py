"""OpenSCAD: parts described as code (great for measured, parametric 3D prints), rendered to STL/3MF and a picture.

openscad_run: an OpenSCAD script runs in OpenSCAD's command line; the model is exported (STL by default, or
3MF/OFF/AMF/DXF/SVG) and a PNG preview is rendered so the brain can check it. Install once:
winget install OpenSCAD.OpenSCAD.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from . import progs
from .registry import Registry, Risk, Tool, ToolContext, params

EXAMPLE = ("// an open box 40 x 30 x 15 mm, 2 mm walls, with a 5 mm hole in the floor\n"
           "$fn = 48;\nwall = 2;\ndifference() {\n  cube([40, 30, 15]);\n"
           "  translate([wall, wall, wall]) cube([40 - 2 * wall, 30 - 2 * wall, 15]);\n"
           "  translate([20, 15, -1]) cylinder(d = 5, h = 4);\n}\n")
# OpenSCAD can read and write files with import()/surface() and the like; reading outside the job folder asks first.
OUTSIDE = re.compile(r"\b(import|surface|include|use)\s*[<(]", re.I)


def exe(cfg: dict) -> str | None:
    return progs.find(cfg, "openscad", [r"OpenSCAD\openscad.com", r"OpenSCAD\openscad.exe", r"OpenSCAD*\openscad.exe"],
                      ["openscad"])


def status(ctx: ToolContext) -> dict:
    b = exe(ctx.cfg)
    return {"installed": bool(b), "path": b or "", "example": EXAMPLE, "folder": str(ctx.workspace / "3d")}


def openscad_run(ctx: ToolContext, script: str, name: str = "part", export: str = "stl", render: bool = True) -> str:
    b = exe(ctx.cfg)
    if not b:
        return "ERROR: OpenSCAD isn't installed on this PC yet (winget install OpenSCAD.OpenSCAD)."
    fmt = export.lower().lstrip(".") if export and export.lower().lstrip(".") in ("stl", "3mf", "off", "amf", "dxf", "svg") else "stl"
    folder = ctx.workspace / "3d"
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^a-z0-9]+', '-', (name or 'part').lower()).strip('-')[:40] or 'part'}"
    src = folder / f"{stem}.scad"
    src.write_text(script, encoding="utf-8")
    out = folder / f"{stem}.{fmt}"
    code, log = progs.run([b, "-o", str(out), "--export-format", "binstl" if fmt == "stl" else fmt, str(src)], timeout=600,
                          stopped=ctx.stopped)
    if code != 0 or not out.exists():
        errs = [ln for ln in log.splitlines() if re.search(r"ERROR|WARNING|error", ln)]
        return f"ERROR: OpenSCAD failed: {' | '.join(errs[-5:]) or progs.tail(log, 500)}"
    note = f"OpenSCAD made {out}"
    if render:
        png = folder / f"{stem}.png"
        progs.run([b, "-o", str(png), "--imgsize=1280,960", "--autocenter", "--viewall", "--colorscheme=Tomorrow", str(src)],
                  timeout=300, stopped=ctx.stopped)
        if png.exists():
            note += f" and a picture {png}"
            try:
                from PIL import Image

                from .pictures import picture

                with Image.open(png) as img:
                    ctx.image = picture(img)
                note += ". The picture is attached: check it matches what was asked"
            except Exception:
                pass
    try:
        if fmt == "stl":
            import struct

            data = out.read_bytes()
            n = struct.unpack("<I", data[80:84])[0]
            xs, ys, zs = [], [], []
            for i in range(min(n, 400000)):
                v = struct.unpack("<9f", data[84 + 50 * i + 12:84 + 50 * i + 48])
                xs += v[0::3]
                ys += v[1::3]
                zs += v[2::3]
            if xs:
                note += f". Size {max(xs) - min(xs):.1f} x {max(ys) - min(ys):.1f} x {max(zs) - min(zs):.1f} mm"
    except Exception:
        pass
    warn = [ln for ln in log.splitlines() if "WARNING" in ln]
    return note + "." + (f" Warnings: {' | '.join(warn[-3:])}" if warn else "")


def _risk(a: dict, ctx: ToolContext) -> Risk:
    return Risk.CONFIRM if OUTSIDE.search(str(a.get("script", ""))) else Risk.SAFE


def register(reg: Registry) -> None:
    reg.add(Tool("openscad_run", "Make a measured 3D-printable part as OpenSCAD code (millimetres): cube, cylinder, "
                 "sphere, translate, rotate, difference, union, hull, minkowski, linear_extrude, text(). Exports STL "
                 "(or 3mf/off/amf/dxf/svg), reports the size and renders a picture to check.",
                 params(["script"], script={"type": "string", "description": "the complete OpenSCAD script"},
                        name={"type": "string"}, export={"type": "string"}, render={"type": "boolean"}),
                 openscad_run, risk_fn=_risk, describe=lambda a: f"Run an OpenSCAD script ({a.get('name', 'part')})"))
