"""3D modelling and CAD: Blender and FreeCAD, driven by Python scripts the brain writes.

blender_run: a bpy script runs in Blender without a window; the scene is saved as .blend,
optionally exported (STL for printing, GLB for the web) and rendered to a picture the brain can
check. freecad_run: a script runs in FreeCADCmd; every solid is saved (.FCStd) and exported as
STL and STEP, and the sizes in millimetres are reported, for measured parts you can 3D print.

Scripts ask first only if they delete files, start programs or reach the internet, like shell
commands. Both programs are found in their usual install folders, or set cad.blender /
cad.freecad in config.yaml; a tool appears only once its program is installed.
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from .registry import Registry, Risk, Tool, ToolContext, params

RISKY = re.compile(r"\b(os\.(remove|unlink|rmdir|removedirs|system|popen|exec\w*|spawn\w*)|shutil\.(rmtree|move)|send2trash"
                   r"|subprocess|urllib|requests|http\.client|socket|ctypes|winreg)\b|\.(unlink|rmdir)\(|\b(exec|eval)\(")

BLENDER_AFTER = r'''

# ---- added by JARVIS: save, export, render ------------------------------------------
import os as _os
import bpy as _bpy
_out, _name = _os.environ["JARVIS_OUT_DIR"], _os.environ["JARVIS_NAME"]
_bpy.ops.wm.save_as_mainfile(filepath=_os.path.join(_out, _name + ".blend"))
for _fmt in _os.environ.get("JARVIS_EXPORT", "").split(","):
    _path = _os.path.join(_out, _name + "." + _fmt)
    try:
        if _fmt == "stl":
            _bpy.ops.wm.stl_export(filepath=_path)
        elif _fmt == "glb":
            _bpy.ops.export_scene.gltf(filepath=_path, export_format="GLB")
        elif _fmt == "obj":
            _bpy.ops.wm.obj_export(filepath=_path)
        print("JARVIS exported", _path)
    except Exception as _e:
        print("JARVIS export failed", _fmt, _e)
if _os.environ.get("JARVIS_RENDER") == "1":
    import mathutils as _mu
    _scene = _bpy.context.scene
    _scene.render.resolution_x, _scene.render.resolution_y = 1280, 720
    _bpy.context.view_layer.update()
    _pts = [o.matrix_world @ _mu.Vector(c) for o in _scene.objects if o.type in ("MESH", "CURVE", "SURFACE", "FONT", "META")
            for c in o.bound_box]
    if _scene.camera is None:
        _bpy.ops.object.camera_add(rotation=(1.15, 0, 0.75))
        _cam = _scene.camera = _bpy.context.active_object
        if _pts:  # stand where everything fits in the picture, with some air around it
            _bpy.context.view_layer.update()
            _at, _ = _cam.camera_fit_coords(_bpy.context.evaluated_depsgraph_get(), [x for p in _pts for x in p])
            _mid = sum(_pts, _mu.Vector()) / len(_pts)
            _cam.location = _at + (_at - _mid) * 0.15
            _far = (_cam.location - _mid).length
            _cam.data.clip_start, _cam.data.clip_end = _far / 100, _far * 10  # tiny and huge models both show
    if not any(o.type == "LIGHT" for o in _scene.objects):
        _bpy.ops.object.light_add(type="SUN", rotation=(0.7, 0.2, 0.3))  # key light from the camera's side
        _bpy.context.active_object.data.energy = 3.5
        _bpy.ops.object.light_add(type="SUN", rotation=(1.0, 0, 2.2))  # a softer one from the other side
        _bpy.context.active_object.data.energy = 1.0
    _scene.render.filepath = _os.path.join(_out, _name + ".png")
    for _engine in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "CYCLES"):  # EEVEE is called BLENDER_EEVEE again in 5.x
        try:
            _scene.render.engine = _engine
            if _engine == "CYCLES":
                _scene.cycles.samples = 32
            _bpy.ops.render.render(write_still=True)
            print("JARVIS rendered", _engine)
            break
        except Exception as _e:
            print("JARVIS render failed", _engine, _e)
'''

FREECAD_AFTER = r'''

# ---- added by JARVIS: save and export every solid ---------------------------------------
import os as _os
import FreeCAD as _App
_out, _name = _os.environ["JARVIS_OUT_DIR"], _os.environ["JARVIS_NAME"]
_docs = list(_App.listDocuments().values())
_doc = _App.ActiveDocument or (_docs[0] if _docs else None)
if _doc is None:
    print("JARVIS: the script made no document")
else:
    _doc.recompute()
    _doc.saveAs(_os.path.join(_out, _name + ".FCStd"))
    _solids = [o for o in _doc.Objects if hasattr(o, "Shape") and not o.Shape.isNull() and o.Shape.Solids
               and not any(p for p in o.InList if hasattr(p, "Shape"))]
    if _solids:
        import Mesh as _Mesh
        import Part as _Part
        _Mesh.export(_solids, _os.path.join(_out, _name + ".stl"))
        _Part.export(_solids, _os.path.join(_out, _name + ".step"))
        for _o in _solids:
            _b = _o.Shape.BoundBox
            print(f"JARVIS solid {_o.Label}: {_b.XLength:.2f} x {_b.YLength:.2f} x {_b.ZLength:.2f} mm, "
                  f"volume {_o.Shape.Volume:.1f} mm3")
    else:
        print("JARVIS: no solids to export")
'''


def find(ctx_cfg: dict, key: str, patterns: list[str], names: list[str]) -> str | None:
    """The program from config, its usual install folders (newest version first), or PATH."""
    configured = (ctx_cfg.get("cad") or {}).get(key)
    if configured:
        return configured if Path(configured).exists() else None
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
            if not base:
                continue
            for pat in patterns:
                hits = sorted(glob.glob(os.path.join(base, pat)), reverse=True)
                if hits:
                    return hits[0]
    for n in names:
        if shutil.which(n):
            return shutil.which(n)
    return None


def blender_exe(cfg: dict) -> str | None:
    return find(cfg, "blender", [r"Blender Foundation\Blender *\blender.exe", r"Programs\Blender Foundation\Blender *\blender.exe"],
                ["blender"])


def freecad_exe(cfg: dict) -> str | None:
    return find(cfg, "freecad", [r"FreeCAD *\bin\FreeCADCmd.exe", r"FreeCAD *\bin\freecadcmd.exe",
                                 r"Programs\FreeCAD *\bin\freecadcmd.exe"], ["freecadcmd", "FreeCADCmd"])


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:40] or "model"


def _risk(a: dict, ctx: ToolContext) -> Risk:
    return Risk.CONFIRM if RISKY.search(str(a.get("script", ""))) else Risk.SAFE


def _run(ctx: ToolContext, exe: str | None, argv_for, script: str, after: str, name: str, env_extra: dict,
         timeout: float) -> tuple[str, Path, str]:
    if not exe:
        raise FileNotFoundError
    folder = ctx.workspace / "3d"
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{_slug(name)}"
    path = folder / f"{stem}.py"
    path.write_text(script.rstrip() + "\n" + after, encoding="utf-8")
    env = {**os.environ, "JARVIS_OUT_DIR": str(folder), "JARVIS_NAME": stem, **env_extra}
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    proc = subprocess.run(argv_for(exe, str(path)), capture_output=True, text=True, errors="replace", env=env,
                          cwd=str(folder), timeout=timeout, stdin=subprocess.DEVNULL, **kwargs)
    log = (proc.stdout or "") + "\n" + (proc.stderr or "")
    return log, folder, stem


def _errors(log: str) -> str:
    lines = [ln for ln in log.splitlines() if re.search(r"Error|Traceback|Exception", ln)]
    return " | ".join(lines[-4:])[:600]


def blender_run(ctx: ToolContext, script: str, name: str = "model", export: str = "", render: bool = True) -> str:
    fmts = [f for f in re.split(r"[,\s]+", (export or "").lower()) if f in ("stl", "glb", "obj")]
    try:
        log, folder, stem = _run(
            ctx, blender_exe(ctx.cfg), lambda exe, p: [exe, "--background", "--factory-startup", "--python-exit-code", "1",
                                                      "--python", p],
            script, BLENDER_AFTER, name, {"JARVIS_EXPORT": ",".join(fmts), "JARVIS_RENDER": "1" if render else "0"},
            float((ctx.cfg.get("cad") or {}).get("timeout", 600)))
    except FileNotFoundError:
        return "Blender isn't installed on this PC yet."
    except subprocess.TimeoutExpired:
        return "ERROR: Blender took too long and was stopped."
    made = sorted(p.name for p in folder.glob(stem + ".*") if p.suffix != ".py")
    if not any(m.endswith(".blend") for m in made):
        return f"ERROR: the script failed in Blender: {_errors(log) or log.strip()[-600:]}"
    note = f"Blender ran the script. Files in {folder}: {', '.join(made)}."
    png = folder / f"{stem}.png"
    if png.exists():
        from PIL import Image

        from .pictures import picture

        with Image.open(png) as img:
            ctx.image = picture(img)
        note += " The render is attached: check it matches what was asked."
    problems = _errors(log)
    return note + (f" Warnings: {problems}" if problems else "")


def freecad_run(ctx: ToolContext, script: str, name: str = "part") -> str:
    try:
        log, folder, stem = _run(ctx, freecad_exe(ctx.cfg), lambda exe, p: [exe, p], script, FREECAD_AFTER, name, {},
                                 float((ctx.cfg.get("cad") or {}).get("timeout", 600)))
    except FileNotFoundError:
        return "FreeCAD isn't installed on this PC yet."
    except subprocess.TimeoutExpired:
        return "ERROR: FreeCAD took too long and was stopped."
    made = sorted(p.name for p in folder.glob(stem + ".*") if p.suffix != ".py")
    sizes = [ln.replace("JARVIS solid ", "") for ln in log.splitlines() if ln.startswith("JARVIS solid ")]
    if not any(m.endswith(".FCStd") for m in made):
        return f"ERROR: the script failed in FreeCAD: {_errors(log) or log.strip()[-600:]}"
    out = f"FreeCAD ran the script. Files in {folder}: {', '.join(made)}."
    if sizes:
        out += " Solids: " + "; ".join(sizes) + "."
    elif "JARVIS: no solids" in log:
        out += " It made no solid shapes, so nothing could be exported for printing."
    problems = _errors(log)
    return out + (f" Warnings: {problems}" if problems else "")


def register(reg: Registry, cfg: dict) -> None:
    script = {"type": "string", "description": "the complete Python script"}
    if blender_exe(cfg):
        reg.add(Tool("blender_run", "Model or animate in Blender: runs a bpy Python script without a window (start from "
                     "an empty scene: delete the default cube). The scene is saved as .blend; export can be stl (3D "
                     "printing), glb (web/games) or obj; render=true attaches a 1280x720 picture to check the result.",
                     params(["script"], script=script, name={"type": "string"}, export={"type": "string"},
                            render={"type": "boolean"}), blender_run, risk_fn=_risk,
                     describe=lambda a: f"Run a Blender script ({a.get('name', 'model')})"))
    if freecad_exe(cfg):
        reg.add(Tool("freecad_run", "Make a precise part in FreeCAD (millimetres): runs a Python script with FreeCAD, Part "
                     "and Sketcher in FreeCADCmd. Make a document with App.newDocument(). Every solid is saved and exported "
                     "as STL (for printing) and STEP, and its size is reported.",
                     params(["script"], script=script, name={"type": "string"}), freecad_run, risk_fn=_risk,
                     describe=lambda a: f"Run a FreeCAD script ({a.get('name', 'part')})"))
