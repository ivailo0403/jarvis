"""Make or change pictures on your own graphics card (stable-diffusion.cpp).

Set up under `pictures:` in config.yaml: the sd-cli command with its model files. The default
plan for an 8 GB AMD card (Vulkan): Z-Image Turbo (Apache 2.0) with its Qwen3-4B text encoder and
the FLUX.1 VAE, 8 steps. The card can't hold the chat model and the picture model at once, so the
local brain pauses while a picture is made and starts again afterwards (pause_brain).

make_picture draws from a description. edit_picture starts from a picture (the photo the user
attached in chat, or a file on the PC) and redraws it to match the prompt — recolour, restyle —
via stable-diffusion.cpp's img2img: pass an init image (--init-img) with --strength and the build
switches to img2img in its default img_gen mode (this build has no separate "img2img" mode).
"""

from __future__ import annotations

import base64
import io
import os
import re
import subprocess
import time
from pathlib import Path

from .registry import Registry, Tool, ToolContext, params

# A hard line, whatever the brain asks: no sexual pictures involving children.
MINOR = re.compile(r"\b(child|children|kid|kids|minor|underage|under-age|teen|teens|preteen|toddler|baby|babies|"
                   r"schoolgirl|schoolboy|loli|shota|young girl|young boy|\d{1,2}[- ]?(yo|year[- ]old))\b", re.I)
SEXUAL = re.compile(r"\b(nude|naked|nsfw|sex|sexual|sexy|erotic|porn|lingerie|undress|topless|explicit|seductive)\b", re.I)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "picture"


def _size(v, default: int) -> int:
    try:
        v = int(v)
    except (TypeError, ValueError):
        v = default
    return max(256, min(1024, round(v / 64) * 64))  # 1024 nearly fills 16 GB of RAM on an 8 GB card


def _blocked(prompt: str) -> str:
    if MINOR.search(prompt) and SEXUAL.search(prompt):
        return "BLOCKED by safety guard: no sexual pictures involving children. Tell the user it was refused."
    return ""


def _places(ctx: ToolContext) -> dict:
    # The helper servers' files ({data}/llm.key) live in the configured data folder, even when this
    # request runs with a sandbox data folder (scripts/test_drive.py).
    from ..config import PROJECT_DIR, resolve_dir

    return {"root": PROJECT_DIR,
            "data": resolve_dir(str((ctx.cfg.get("paths") or {}).get("data", "data"))),
            "home": Path.home()}


def _run_sd(ctx: ToolContext, pcfg: dict, extra: list[str], out: Path) -> tuple[str, float]:
    """Run sd-cli with the command prefix filled plus `extra`, pausing the local brain if set.
    Returns ("", seconds) on success (the picture is at `out`), or (error_message, seconds)."""
    from ..config import PROJECT_DIR
    from ..services import _fill

    places = _places(ctx)
    argv = [_fill(str(a), places) for a in pcfg["command"]] + list(extra)

    power = paused = None
    if pcfg.get("pause_brain", True):
        from ..dashboard.power import Power

        power = Power(ctx.cfg, places, places["data"] / "logs")  # the live brain's own log, never a sandbox's
        names = {s["name"] for s in power.service_status(max_age=0) if s["up"] and s["name"] in set(pcfg.get("pause", ["brain"]))}
        paused = {n for n, stopped in power.sleep(only=names).items() if stopped} if names else set()
    began = time.monotonic()
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL,
                              timeout=float(pcfg.get("timeout", 900)), cwd=str(PROJECT_DIR), **kwargs)
    except subprocess.TimeoutExpired:
        return "ERROR: the picture took too long and was stopped.", 0.0
    except OSError as e:
        return f"ERROR: couldn't start the picture maker: {e}", 0.0
    finally:
        if power is not None and paused:
            power.wake(only=paused)
    seconds = time.monotonic() - began
    if proc.returncode != 0 or not out.exists():
        tail = " ".join((proc.stderr or proc.stdout or "").split())[-400:]
        return f"ERROR: the picture maker failed (exit {proc.returncode}): {tail}", seconds
    return "", seconds


def make_picture(ctx: ToolContext, prompt: str, width: int = 768, height: int = 768, seed: int = -1,
                 avoid: str = "") -> str:
    from .pictures import picture

    if blocked := _blocked(prompt):
        return blocked
    pcfg = ctx.cfg.get("pictures") or {}
    if not pcfg.get("command"):
        return "Picture making isn't set up on this PC yet (pictures: in config.yaml)."
    w, h = _size(width, 768), _size(height, 768)
    folder = ctx.workspace / "pictures"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{_slug(prompt)}.png"
    extra = ["-p", prompt, "-W", str(w), "-H", str(h), "-s", str(int(seed)), "-o", str(out)]
    if avoid:
        extra += ["-n", avoid]
    err, seconds = _run_sd(ctx, pcfg, extra, out)
    if err:
        return err
    from PIL import Image

    with Image.open(out) as img:
        ctx.image = picture(img)
    return (f"Made a {w}x{h} picture in {seconds:.0f} s, saved to {out} (tell the user this exact folder: "
            f"{out.parent}). It is attached so you can check it.")


def _source_image(ctx: ToolContext, source: str):
    """The picture edit_picture should start from: a file path if given, else the photo attached in
    chat. Returns (PIL image, error_message); exactly one is set."""
    from PIL import Image

    if source:
        p = ctx.resolve(source)
        if not ctx.inside_roots(p) or not p.exists():
            return None, f"ERROR: I can't find that image to edit on this PC: {source}"
        try:
            return Image.open(p), ""
        except Exception as e:  # noqa: BLE001 - PIL raises many types for a bad image
            return None, f"ERROR: couldn't open that image: {type(e).__name__}: {e}"
    if ctx.last_photo:
        try:
            return Image.open(io.BytesIO(base64.b64decode(ctx.last_photo["data"]))), ""
        except Exception as e:  # noqa: BLE001
            return None, f"ERROR: couldn't read the attached photo: {type(e).__name__}: {e}"
    return None, ("There's no photo to change. Ask the user to attach one in chat (the Photo button), "
                  "or give a file path to an image on this PC.")


def edit_picture(ctx: ToolContext, prompt: str, strength: float = 0.55, source: str = "",
                 avoid: str = "", seed: int = -1) -> str:
    from .pictures import picture

    if blocked := _blocked(prompt):
        return blocked
    pcfg = ctx.cfg.get("pictures") or {}
    if not pcfg.get("command"):
        return "Picture making isn't set up on this PC yet (pictures: in config.yaml)."

    from PIL import Image

    src, err = _source_image(ctx, source)
    if err:
        return err
    folder = ctx.workspace / "pictures"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    init_path = folder / f"{stamp}-{_slug(prompt)}-from.png"
    with src:
        iw, ih = src.size
        scale = min(1.0, 1024 / max(iw, ih))  # keep the photo's shape; long side at most 1024
        w, h = _size(round(iw * scale), 768), _size(round(ih * scale), 768)
        src.convert("RGB").resize((w, h), Image.LANCZOS).save(init_path, "PNG")

    strength = max(0.1, min(0.95, float(strength)))  # low = close to the photo, high = more change
    out = folder / f"{stamp}-{_slug(prompt)}.png"
    # This sd.cpp build does img2img in the default img_gen mode when an init image is given (there is no
    # separate "img2img" mode — passing -M img2img errors "invalid mode"). So: -i init + --strength.
    extra = ["-i", str(init_path), "--strength", f"{strength:g}",
             "-p", prompt, "-W", str(w), "-H", str(h), "-s", str(int(seed)), "-o", str(out)]
    if avoid:
        extra += ["-n", avoid]
    err, seconds = _run_sd(ctx, pcfg, extra, out)
    if err:
        return err
    with Image.open(out) as img:
        ctx.image = picture(img)
    return (f"Changed the photo in {seconds:.0f} s at strength {strength:g}, saved the new {w}x{h} picture to "
            f"{out} (tell the user this exact folder: {out.parent}). It is attached so you can check it. "
            f"A whole-picture edit changes everything a little; if too much changed, run it again at a lower "
            f"strength, and if too little, a higher one.")


def register(reg: Registry) -> None:
    reg.add(Tool("make_picture", "Make a picture from a description on this PC's graphics card (768x768 by default, about a "
                 "minute; up to 1024, slower; the local brain pauses meanwhile). Describe it in English: subject, style, light, composition. avoid lists what "
                 "should not appear. Saves a PNG in the workspace's pictures folder.",
                 params(["prompt"], prompt={"type": "string"}, width={"type": "integer"}, height={"type": "integer"},
                        seed={"type": "integer"}, avoid={"type": "string"}),
                 make_picture, describe=lambda a: f"Make a picture: {a['prompt'][:80]}"))
    reg.add(Tool("edit_picture", "Change an existing photo on this PC's graphics card: start from a picture and redraw it to "
                 "match the prompt (recolour, restyle, swap a material). Uses the photo the user attached in chat, or give "
                 "`source` as a file path to an image. `prompt` describes the whole result you want, e.g. 'a living room with "
                 "a dark green wooden cabinet'. `strength` 0.1-0.95 (default 0.55): low keeps the photo close, high changes "
                 "more. This redraws the whole picture, so small details shift; it is not a precise, cabinet-only change. The "
                 "local brain pauses meanwhile. Saves a PNG in the workspace's pictures folder and attaches it.",
                 params(["prompt"], prompt={"type": "string"}, strength={"type": "number"}, source={"type": "string"},
                        avoid={"type": "string"}, seed={"type": "integer"}),
                 edit_picture, describe=lambda a: f"Change a photo: {a['prompt'][:80]}"))
