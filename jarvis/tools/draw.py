"""Make pictures from a description, on your own graphics card (stable-diffusion.cpp).

Set up under `pictures:` in config.yaml: the sd-cli command with its model files. The default
plan for an 8 GB AMD card (Vulkan): Z-Image Turbo (Apache 2.0) with its Qwen3-4B text encoder and
the FLUX.1 VAE, 8 steps. The card can't hold the chat model and the picture model at once, so the
local brain pauses while a picture is made and starts again afterwards (pause_brain).
"""

from __future__ import annotations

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


def make_picture(ctx: ToolContext, prompt: str, width: int = 768, height: int = 768, seed: int = -1,
                 avoid: str = "") -> str:
    from ..config import PROJECT_DIR
    from ..services import _fill
    from .pictures import picture

    if MINOR.search(prompt) and SEXUAL.search(prompt):
        return "BLOCKED by safety guard: no sexual pictures involving children. Tell the user it was refused."
    pcfg = ctx.cfg.get("pictures") or {}
    if not pcfg.get("command"):
        return "Picture making isn't set up on this PC yet (pictures: in config.yaml)."
    from ..config import resolve_dir

    # The helper servers' files ({data}/llm.key) live in the configured data folder, even when this
    # request runs with a sandbox data folder (scripts/test_drive.py).
    places = {"root": PROJECT_DIR, "data": resolve_dir(str((ctx.cfg.get("paths") or {}).get("data", "data"))), "home": Path.home()}
    argv = [_fill(str(a), places) for a in pcfg["command"]]
    w, h = _size(width, 768), _size(height, 768)
    folder = ctx.workspace / "pictures"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{_slug(prompt)}.png"
    argv += ["-p", prompt, "-W", str(w), "-H", str(h), "-s", str(int(seed)), "-o", str(out)]
    if avoid:
        argv += ["-n", avoid]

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
        return "ERROR: the picture took too long and was stopped."
    except OSError as e:
        return f"ERROR: couldn't start the picture maker: {e}"
    finally:
        if power is not None and paused:
            power.wake(only=paused)
    seconds = time.monotonic() - began
    if proc.returncode != 0 or not out.exists():
        tail = " ".join((proc.stderr or proc.stdout or "").split())[-400:]
        return f"ERROR: the picture maker failed (exit {proc.returncode}): {tail}"
    from PIL import Image

    with Image.open(out) as img:
        ctx.image = picture(img)
    return (f"Made a {w}x{h} picture in {seconds:.0f} s, saved to {out} (tell the user this exact folder: "
            f"{out.parent}). It is attached so you can check it.")


def register(reg: Registry) -> None:
    reg.add(Tool("make_picture", "Make a picture from a description on this PC's graphics card (768x768 by default, about a "
                 "minute; up to 1024, slower; the local brain pauses meanwhile). Describe it in English: subject, style, light, composition. avoid lists what "
                 "should not appear. Saves a PNG in the workspace's pictures folder.",
                 params(["prompt"], prompt={"type": "string"}, width={"type": "integer"}, height={"type": "integer"},
                        seed={"type": "integer"}, avoid={"type": "string"}),
                 make_picture, describe=lambda a: f"Make a picture: {a['prompt'][:80]}"))
