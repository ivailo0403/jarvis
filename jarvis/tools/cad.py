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
            # STL is unitless and slicers read it as millimetres; Blender works in metres, so scale up
            # (1 Blender unit -> 1000 mm) or a 0.9-unit model would print as a 0.9 mm speck.
            try:
                _bpy.ops.wm.stl_export(filepath=_path, global_scale=1000.0)
            except TypeError:  # older Blender spells it differently
                _bpy.ops.export_mesh.stl(filepath=_path, global_scale=1000.0)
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


# Ready-made helpers, loaded before every script (one import line, so error line numbers stay
# almost right). Small models trip over the bpy API (material nodes renamed, colours that need 4
# numbers, render engines renamed between versions), so the common things are done here, once, right.
BLENDER_HELPERS = r"""
import math
import bpy
import mathutils
from mathutils import Euler, Matrix, Vector

NAMED = {"red": "#c0392b", "green": "#3d8b37", "dark green": "#1f5e2a", "blue": "#2e6fd1", "yellow": "#f1c40f",
         "orange": "#e67e22", "white": "#f2f2f2", "black": "#111111", "grey": "#8a8a8a", "gray": "#8a8a8a",
         "brown": "#6b4423", "wood": "#9c6b3c", "bark": "#5a3a22", "leaf": "#3f8f3a", "sand": "#d8c38f",
         "stone": "#8c8a85", "gold": "#d4a017", "silver": "#c0c0c0", "pink": "#e88fb0", "purple": "#7d3c98"}


def _linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def rgba(color):
    # A colour as Blender wants it (4 numbers, linear). Takes a name, '#rrggbb', or 3-4 numbers 0-1 or 0-255.
    if isinstance(color, str):
        h = NAMED.get(color.strip().lower(), color).strip().lstrip("#")
        try:
            nums = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)] + [1.0] if len(h) == 6 else None
        except ValueError:
            nums = None
        nums = nums or [0.54, 0.54, 0.54, 1.0]  # a name it doesn't know: grey rather than an error
    else:
        nums = [float(x) for x in color]
        if max(nums[:3]) > 1:
            nums = [x / 255 for x in nums[:3]] + nums[3:]
        nums = (nums + [1.0])[:4] if len(nums) >= 3 else [nums[0]] * 3 + [1.0]
    return tuple(_linear(c) for c in nums[:3]) + (nums[3],)


def material(name="Material", color="grey", roughness=0.5, metallic=0.0, emission=0.0):
    # A material with this colour, ready to give to objects with paint(obj, mat).
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    try:
        mat.use_nodes = True  # always on in Blender 5, needed before
    except Exception:
        pass
    col = rgba(color)
    mat.diffuse_color = col
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    bsdf = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        out = next((n for n in nodes if n.type == "OUTPUT_MATERIAL"), None) or nodes.new("ShaderNodeOutputMaterial")
        links.new(bsdf.outputs[0], out.inputs[0])
    sockets = bsdf.inputs
    sockets["Base Color"].default_value = col
    sockets["Roughness"].default_value = roughness
    sockets["Metallic"].default_value = metallic
    if emission:
        for key in ("Emission Color", "Emission"):
            if key in sockets:
                sockets[key].default_value = col
                break
        if "Emission Strength" in sockets:
            sockets["Emission Strength"].default_value = emission
    return mat


def paint(obj, color_or_material):
    # Give an object a colour (name, '#rrggbb', numbers) or a material from material().
    mat = color_or_material if isinstance(color_or_material, bpy.types.Material) else \
        material(f"{obj.name}-colour", color_or_material)
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    return obj


def _made(name, color, rotation):
    obj = bpy.context.active_object
    if name:
        obj.name = name
    if rotation:
        obj.rotation_euler = Euler([math.radians(a) for a in rotation])
    if color is not None:
        paint(obj, color)
    return obj


def _pick(kw, names, default):
    # Small models use other names for the same thing (location for at, height for depth...): take any.
    for n in names:
        if n in kw:
            return kw.pop(n)
    return default


def cube(size=1.0, at=(0, 0, 0), color=None, name=None, rotation=None, **kw):
    # A box: size is one number or (x, y, z). at is its centre. rotation in degrees (x, y, z).
    at = _pick(kw, ("location", "position", "pos", "center"), at)
    if "radius" in kw:
        size = 2 * kw.pop("radius")
    size = _pick(kw, ("scale", "dimensions", "dims"), size)
    bpy.ops.mesh.primitive_cube_add(size=1, location=at)
    obj = bpy.context.active_object
    obj.scale = (size, size, size) if isinstance(size, (int, float)) else tuple(size)
    return _made(name, color, rotation)


def cylinder(radius=0.5, depth=1.0, at=(0, 0, 0), vertices=32, color=None, name=None, rotation=None, **kw):
    at = _pick(kw, ("location", "position", "pos", "center"), at)
    depth = _pick(kw, ("height", "length", "h"), depth)
    vertices = _pick(kw, ("segments", "sides"), vertices)
    radius = _pick(kw, ("r", "radius1"), radius)
    bpy.ops.mesh.primitive_cylinder_add(vertices=vertices, radius=radius, depth=depth, location=at)
    return _made(name, color, rotation)


def cone(radius=0.5, depth=1.0, at=(0, 0, 0), top=0.0, vertices=32, color=None, name=None, rotation=None, **kw):
    at = _pick(kw, ("location", "position", "pos", "center"), at)
    depth = _pick(kw, ("height", "length", "h"), depth)
    vertices = _pick(kw, ("segments", "sides"), vertices)
    radius = _pick(kw, ("radius1", "r", "bottom", "base"), radius)
    top = _pick(kw, ("radius2", "top_radius"), top)
    bpy.ops.mesh.primitive_cone_add(vertices=vertices, radius1=radius, radius2=top, depth=depth, location=at)
    return _made(name, color, rotation)


def sphere(radius=0.5, at=(0, 0, 0), detail=2, low_poly=False, color=None, name=None, **kw):
    at = _pick(kw, ("location", "position", "pos", "center"), at)
    radius = _pick(kw, ("r", "size"), radius)
    if low_poly:
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=max(1, detail), radius=radius, location=at)
    else:
        bpy.ops.mesh.primitive_uv_sphere_add(segments=16 * detail, ring_count=8 * detail, radius=radius, location=at)
    return _made(name, color, None)


def torus(major=1.0, minor=0.25, at=(0, 0, 0), color=None, name=None, rotation=None, **kw):
    at = _pick(kw, ("location", "position", "pos", "center"), at)
    major = _pick(kw, ("major_radius", "radius"), major)
    minor = _pick(kw, ("minor_radius", "thickness"), minor)
    bpy.ops.mesh.primitive_torus_add(major_radius=major, minor_radius=minor, location=at)
    return _made(name, color, rotation)


def plane(size=10.0, at=(0, 0, 0), color=None, name=None, **kw):
    at = _pick(kw, ("location", "position", "pos", "center"), at)
    bpy.ops.mesh.primitive_plane_add(size=size, location=at)
    return _made(name, color, None)


def smooth(obj, on=True):
    for poly in obj.data.polygons:
        poly.use_smooth = on
    return obj


def clear():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)


def render_later(*args, **kwargs):
    # Rendering happens after the script, once a camera and lights are in place: calls in the script wait for it.
    print("JARVIS: the render is made after the script")
    return {"FINISHED"}


def show(*objects, **kwargs):
    # Nothing to do in Blender: everything in the scene is saved and rendered.
    return objects[0] if objects else None


clear()  # every script starts from an empty scene (no default cube, camera or light)
"""

FREECAD_HELPERS = r"""
import math
import FreeCAD
import FreeCAD as App
import Part
from FreeCAD import Vector

if not hasattr(Part, "Vector"):
    Part.Vector = Vector  # a common slip
AXES = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}


def _axis(axis):
    if isinstance(axis, str) and axis.lower() in AXES:
        return Vector(*AXES[axis.lower()])
    if isinstance(axis, (list, tuple)) or isinstance(axis, Vector):
        return Vector(*axis)
    return Vector(0, 0, 1)  # True, None or a slip: straight up


def _v(at):
    if isinstance(at, Vector):
        return at
    at = list(at or (0, 0, 0)) + [0, 0, 0]
    return Vector(at[0], at[1], at[2])


def box(x, y=None, z=None, at=(0, 0, 0), center=False, **kw):
    # A box x by y by z mm (one number: a cube). at is its corner, or its centre with center=True.
    at = kw.pop("location", kw.pop("position", kw.pop("pos", at)))
    y = x if y is None else y
    z = x if z is None else z
    p = _v(at) - (Vector(x / 2, y / 2, z / 2) if center else Vector(0, 0, 0))
    return Part.makeBox(x, y, z, p)


def cylinder(radius, height, at=(0, 0, 0), axis="z", center=False, **kw):
    # center=True: at is the middle of the cylinder, not the middle of its base.
    at = kw.pop("location", kw.pop("position", kw.pop("pos", at)))
    d = _axis(axis)
    p = _v(at) - (Vector(d.x * height / 2, d.y * height / 2, d.z * height / 2) if center else Vector(0, 0, 0))
    return Part.makeCylinder(radius, height, p, d)


def cone(radius1, radius2, height, at=(0, 0, 0), axis="z", **kw):
    at = kw.pop("location", kw.pop("position", kw.pop("pos", at)))
    return Part.makeCone(radius1, radius2, height, _v(at), _axis(axis))


def sphere(radius, at=(0, 0, 0), **kw):
    at = kw.pop("location", kw.pop("position", kw.pop("pos", at)))
    return Part.makeSphere(radius, _v(at))


def cut(shape, *tools):
    for t in tools:
        shape = shape.cut(t)
    return shape


def fuse(shape, *others):
    for o in others:
        shape = shape.fuse(o)
    return shape.removeSplitter()


def _axis_name(axis):
    # The nearest straight axis as "x"/"y"/"z". A direction vector like (0,1,0) maps to "y"
    # (its biggest component), so passing a vector no longer silently drills straight up.
    if isinstance(axis, str) and axis.lower() in AXES:
        return axis.lower()
    if isinstance(axis, (list, tuple, Vector)):
        d = _axis(axis)
        return max(("x", "y", "z"), key=lambda k: abs(getattr(d, k)))
    return "z"


def hole(shape, diameter, at=None, axis="z", depth=None):
    # A round hole, straight through the part unless depth (mm) is given. at is the hole centre
    # across the axis: (x, y) for axis z, (y, z) for x, (x, z) for y. A full (x, y, z) point works
    # too (the coordinate along the axis is ignored). axis is "x"/"y"/"z" or a direction vector.
    b = shape.BoundBox
    a = _axis_name(axis)
    lo, hi = {"x": (b.XMin, b.XMax), "y": (b.YMin, b.YMax), "z": (b.ZMin, b.ZMax)}[a]
    mid = {"x": (b.Center.y, b.Center.z), "y": (b.Center.x, b.Center.z), "z": (b.Center.x, b.Center.y)}[a]
    if at is None:
        u, v = mid
    else:
        c = list(at)
        u, v = ({"x": (c[1], c[2]), "y": (c[0], c[2]), "z": (c[0], c[1])}[a] if len(c) >= 3 else (c[0], c[1]))
    length = (hi - lo + 2) if depth is None else depth + 1
    start = hi + 1 - length if depth is not None else lo - 1
    p = {"x": (start, u, v), "y": (u, start, v), "z": (u, v, start)}[a]
    return shape.cut(Part.makeCylinder(diameter / 2, length, Vector(*p), _axis(a)))


def fillet(shape, radius, edges=None):
    return shape.makeFillet(radius, edges or shape.Edges)


def chamfer(shape, size, edges=None):
    return shape.makeChamfer(size, edges or shape.Edges)


def show(shape, name="Part"):
    # Put a shape in the document, so it is saved, exported (STL, STEP) and measured.
    doc = App.ActiveDocument or App.newDocument("Model")
    obj = doc.addObject("Part::Feature", name)
    obj.Shape = shape
    doc.recompute()
    return obj
"""

BLENDER_EXAMPLE = ("trunk = cylinder(radius=0.15, depth=1.2, at=(0, 0, 0.6), vertices=8, color='bark')\n"
                   "crown = cone(radius=0.9, depth=1.8, at=(0, 0, 2.0), vertices=8, color='leaf')\n"
                   "ground = plane(size=6, color='sand')")
FREECAD_EXAMPLE = ("part = box(20, 20, 20)\npart = hole(part, 5)  # 5 mm hole through the middle, top to bottom\n"
                   "show(part, 'Cube')")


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


# Common slips in scripts from small models, mended before the script runs.
BLENDER_MENDS = [(re.compile(r"\bbpy\.ops\.render\.render\s*\("), "render_later("),
                 (re.compile(r"select_all\(\s*action\s*=\s*(['\"])DELETE\1\s*\)"), "select_all(action='SELECT')")]


def _mend(script: str, mends: list) -> str:
    for pattern, repl in mends:
        script = pattern.sub(repl, script)
    return script


HELPER_LINE = ("import os as _jos, sys as _jsys; _jsys.dont_write_bytecode = True; "
               "_jsys.path.insert(0, _jos.environ['JARVIS_OUT_DIR']); "
               "from {module} import *  # JARVIS helpers\n")


def _run(ctx: ToolContext, exe: str | None, argv_for, script: str, after: str, name: str, env_extra: dict,
         timeout: float, helpers: tuple[str, str] | None = None) -> tuple[str, Path, str]:
    if not exe:
        raise FileNotFoundError
    folder = ctx.workspace / "3d"
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{_slug(name)}"
    path = folder / f"{stem}.py"
    head = ""
    if helpers:
        module, code = helpers
        (folder / f"{module}.py").write_text(code.lstrip(), encoding="utf-8")
        head = HELPER_LINE.format(module=module)
    path.write_text(head + script.rstrip() + "\n" + after, encoding="utf-8")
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
    script = _mend(script, BLENDER_MENDS)
    try:
        log, folder, stem = _run(
            ctx, blender_exe(ctx.cfg), lambda exe, p: [exe, "--background", "--factory-startup", "--python-exit-code", "1",
                                                      "--python", p],
            script, BLENDER_AFTER, name, {"JARVIS_EXPORT": ",".join(fmts), "JARVIS_RENDER": "1" if render else "0"},
            float((ctx.cfg.get("cad") or {}).get("timeout", 600)), ("jarvis_blender", BLENDER_HELPERS))
    except FileNotFoundError:
        return "Blender isn't installed on this PC yet."
    except subprocess.TimeoutExpired:
        return "ERROR: Blender took too long and was stopped."
    made = sorted(p.name for p in folder.glob(stem + ".*") if p.suffix != ".py")
    if not any(m.endswith(".blend") for m in made):
        return (f"ERROR: the script failed in Blender: {_errors(log) or log.strip()[-600:]}\n"
                "Rewrite the whole script with the ready-made helpers (already loaded) instead of raw bpy: shapes "
                "with cube/cylinder/cone/sphere/plane, colours with color='name' or paint(obj, color). Don't add a "
                "camera, lights or a render call: they're done for you. A complete script that works:\n"
                f"{BLENDER_EXAMPLE}")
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


# A Blender script: clear the default scene, import an STL, then let the usual render block frame and
# shoot it. Used to give a FreeCAD part a picture the brain (and the user) can actually look at.
_STL_IMPORT = (
    "import os as _o, bpy as _b\n"
    "for _ob in list(_b.data.objects):\n    _b.data.objects.remove(_ob, do_unlink=True)\n"
    "try:\n    _b.ops.wm.stl_import(filepath=_o.environ['JARVIS_STL'])\n"
    "except Exception:\n    _b.ops.import_mesh.stl(filepath=_o.environ['JARVIS_STL'])\n")


def _render_stl(ctx: ToolContext, stl: Path, folder: Path, stem: str) -> Path | None:
    """Render a part's STL to a picture with Blender (it's installed), best-effort; returns the PNG or None."""
    exe = blender_exe(ctx.cfg)
    if not exe or not stl.exists():
        return None
    py = folder / f"{stem}-view.py"
    try:
        py.write_text(_STL_IMPORT + BLENDER_AFTER, encoding="utf-8")
        env = {**os.environ, "JARVIS_OUT_DIR": str(folder), "JARVIS_NAME": f"{stem}-view",
               "JARVIS_STL": str(stl), "JARVIS_EXPORT": "", "JARVIS_RENDER": "1"}
        kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        subprocess.run([exe, "--background", "--factory-startup", "--python-exit-code", "1", "--python", str(py)],
                       capture_output=True, text=True, errors="replace", env=env, cwd=str(folder),
                       timeout=float((ctx.cfg.get("cad") or {}).get("timeout", 300)), stdin=subprocess.DEVNULL, **kwargs)
    except Exception:
        return None
    png = folder / f"{stem}-view.png"
    return png if png.exists() else None


def freecad_run(ctx: ToolContext, script: str, name: str = "part", render: bool = True) -> str:
    try:
        log, folder, stem = _run(ctx, freecad_exe(ctx.cfg), lambda exe, p: [exe, p], script, FREECAD_AFTER, name, {},
                                 float((ctx.cfg.get("cad") or {}).get("timeout", 600)), ("jarvis_freecad", FREECAD_HELPERS))
    except FileNotFoundError:
        return "FreeCAD isn't installed on this PC yet."
    except subprocess.TimeoutExpired:
        return "ERROR: FreeCAD took too long and was stopped."
    made = sorted(p.name for p in folder.glob(stem + ".*") if p.suffix != ".py")
    sizes = [ln.replace("JARVIS solid ", "") for ln in log.splitlines() if ln.startswith("JARVIS solid ")]
    if not any(m.endswith(".FCStd") for m in made):
        return (f"ERROR: the script failed in FreeCAD: {_errors(log) or log.strip()[-600:]}\n"
                f"Use the ready-made helpers where you can. A script that works:\n{FREECAD_EXAMPLE}")
    out = f"FreeCAD ran the script. Files in {folder}: {', '.join(made)}."
    if sizes:
        out += (" Solids: " + "; ".join(sizes) + ". Check the sizes and volume match what was asked "
                "(a hole through a part takes away pi x r x r x its length).")
    elif "JARVIS: no solids" in log:
        out += " It made no solid shapes, so nothing could be exported for printing."
    if render and (folder / f"{stem}.stl").exists():
        png = _render_stl(ctx, folder / f"{stem}.stl", folder, stem)
        if png:
            from PIL import Image

            from .pictures import picture
            try:
                with Image.open(png) as img:
                    ctx.image = picture(img)
                out += " A picture of the part is attached: check it matches what was asked."
            except Exception:
                pass
    problems = _errors(log)
    return out + (f" Warnings: {problems}" if problems else "")


def register(reg: Registry, cfg: dict) -> None:
    script = {"type": "string", "description": "the complete Python script"}
    if blender_exe(cfg):
        reg.add(Tool("blender_run", "Model or animate in Blender: runs a bpy Python script without a window, in an "
                     "empty scene. Ready to use, no import needed: bpy, math, Vector; cube(size, at, color), "
                     "cylinder(radius, depth, at, vertices, color), cone(radius, depth, at, top, vertices, color), "
                     "sphere(radius, at, low_poly, color), torus, plane(size, at, color); every one also takes name and "
                     "rotation (degrees) and returns the object; color is a name ('red', 'wood', 'leaf'), '#rrggbb' or "
                     "numbers; paint(obj, color); material(name, color, roughness, metallic). Camera, lights and "
                     "render engine are added for you. The scene is saved as .blend; export can be stl (3D printing), "
                     "glb (web/games) or obj; render=true attaches a 1280x720 picture to check the result.",
                     params(["script"], script=script, name={"type": "string"}, export={"type": "string"},
                            render={"type": "boolean"}), blender_run, risk_fn=_risk,
                     describe=lambda a: f"Run a Blender script ({a.get('name', 'model')})"))
    if freecad_exe(cfg):
        reg.add(Tool("freecad_run", "Make a precise part in FreeCAD (millimetres): runs a Python script in FreeCADCmd. "
                     "Ready to use, no import needed: App, Part, Vector; box(x, y, z, at, center), cylinder(radius, "
                     "height, at, axis), cone, sphere, cut(a, b), fuse(a, b), hole(part, diameter, at, axis, depth) "
                     "(straight through unless depth; at is the centre across the axis, 2 or 3 numbers; axis is "
                     "'x'/'y'/'z' or a direction), fillet(part, r), chamfer(part, size), and show(shape, name), "
                     "which you must call for every finished part. Every shown solid is saved and exported as STL "
                     "(for printing) and STEP, its size and volume are reported, and render=true (default) attaches "
                     "a picture of the part to check it.",
                     params(["script"], script=script, name={"type": "string"}, render={"type": "boolean"}),
                     freecad_run, risk_fn=_risk,
                     describe=lambda a: f"Run a FreeCAD script ({a.get('name', 'part')})"))
