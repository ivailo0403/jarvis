"""Upscale pictures with Upscayl (AI upscaling on the graphics card through Vulkan, so AMD cards work).

upscale: a picture (or a whole folder of them) made 2, 3 or 4 times bigger with one of Upscayl's models,
saved in the workspace's "upscaled" folder. Uses the upscayl-bin program that ships inside the Upscayl
app (install once: winget install Upscayl.Upscayl). Set programs.upscayl in config.yaml if it lives elsewhere.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from . import progs
from .registry import Registry, Tool, ToolContext, params

PICS = {".png", ".jpg", ".jpeg", ".webp"}
PATTERNS = [r"Upscayl\resources\bin\upscayl-bin.exe", r"Programs\Upscayl\resources\bin\upscayl-bin.exe",
            r"upscayl\current\resources\bin\upscayl-bin.exe"]
# What each of Upscayl's own models is good at (others found in the models folder are offered too).
MODELS = {
    "upscayl-standard-4x": "photos and most pictures (the default)",
    "upscayl-lite-4x": "fast, for quick results",
    "high-fidelity-4x": "photos, keeps fine detail",
    "remacri-4x": "natural photos, sharp",
    "ultramix-balanced-4x": "a mix of sharp and smooth",
    "ultrasharp-4x": "very sharp edges",
    "digital-art-4x": "drawings, anime and digital art",
}


def exe(cfg: dict) -> str | None:
    return progs.find(cfg, "upscayl", PATTERNS, ["upscayl-bin"])


def models_dir(binary: str) -> Path:
    return Path(binary).resolve().parent.parent / "models"


def models(cfg: dict) -> list[str]:
    b = exe(cfg)
    found = sorted({p.stem for p in models_dir(b).glob("*.param")}) if b and models_dir(b).is_dir() else []
    return [m for m in MODELS if m in found] + [m for m in found if m not in MODELS] if found else list(MODELS)


def status(ctx: ToolContext) -> dict:
    b = exe(ctx.cfg)
    return {"installed": bool(b), "path": b or "", "models": [{"id": m, "what": MODELS.get(m, "")} for m in models(ctx.cfg)],
            "folder": str(ctx.workspace / "upscaled")}


def upscale(ctx: ToolContext, path: str, scale: int = 4, model: str = "", format: str = "png") -> str:  # noqa: A002
    b = exe(ctx.cfg)
    if not b:
        return "ERROR: Upscayl isn't installed on this PC yet (winget install Upscayl.Upscayl)."
    src = ctx.resolve(path)
    if not src.exists():
        return f"ERROR: there is no {src}."
    pics = [src] if src.is_file() else sorted(p for p in src.iterdir() if p.suffix.lower() in PICS)[:200]
    if not pics or (src.is_file() and src.suffix.lower() not in PICS):
        return "ERROR: Upscayl takes PNG, JPG or WEBP pictures."
    have = models(ctx.cfg)
    model = model if model in have else ("upscayl-standard-4x" if "upscayl-standard-4x" in have else have[0])
    scale = max(2, min(4, int(scale or 4)))
    fmt = format.lower().lstrip(".") if format and format.lower().lstrip(".") in ("png", "jpg", "webp") else "png"
    out_dir = ctx.workspace / "upscaled"
    out_dir.mkdir(parents=True, exist_ok=True)
    made, problems = [], []
    t0 = time.time()
    for p in pics:
        if ctx.stopped and ctx.stopped():
            problems.append("stopped")
            break
        out = out_dir / f"{p.stem}-{scale}x-{re.sub(r'[^a-z0-9]+', '', model.split('-')[0])}.{fmt}"
        code, log = progs.run([b, "-i", str(p), "-o", str(out), "-s", str(scale), "-m", str(models_dir(b)), "-n", model,
                               "-f", fmt], timeout=900, stopped=ctx.stopped)
        if code == 0 and out.exists():
            made.append(out)
        else:
            problems.append(f"{p.name}: {progs.tail(log, 200)}")
    if not made:
        return "ERROR: Upscayl didn't make a picture. " + " | ".join(problems)[:600]
    try:
        from PIL import Image

        from .pictures import picture

        with Image.open(made[0]) as img:
            size = f"{img.width} x {img.height}"
            ctx.image = picture(img)
    except Exception:
        size = "?"
    text = (f"Upscaled {len(made)} picture(s) {scale}x with {model} in {time.time() - t0:.0f} s (first one is now {size}). "
            f"Files:\n" + "\n".join(str(m) for m in made[:20]))
    return text + (f"\nProblems: {' | '.join(problems)[:400]}" if problems else "")


def register(reg: Registry) -> None:
    reg.add(Tool("upscale", "Make pictures bigger and sharper with AI (Upscayl, on the graphics card): a picture or a "
                 "folder of them, 2/3/4 times. Models: " + "; ".join(f"{k}: {v}" for k, v in MODELS.items()) + ".",
                 params(["path"], path={"type": "string", "description": "a picture or a folder of pictures"},
                        scale={"type": "integer", "enum": [2, 3, 4]}, model={"type": "string"},
                        format={"type": "string", "enum": ["png", "jpg", "webp"]}),
                 upscale, describe=lambda a: f"Upscale {Path(str(a.get('path', ''))).name} {a.get('scale', 4)}x"))
