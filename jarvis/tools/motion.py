"""Motion graphics: short animated videos rendered from HTML + CSS + GSAP, no graphics card needed.

motion_make writes an HTML "composition" (a page with a paused GSAP timeline) and renders it to an MP4
with HeyGen's HyperFrames (headless Chrome seeks each frame, FFmpeg encodes them). Good for title cards,
lower-thirds, logo stings, kinetic text, simple explainer animations. Install once on the PC:
Node.js 22+ and FFmpeg, then `npm install -g hyperframes` (scripts/media/install_motion.ps1).

The brain can pass a whole composition as `html`, or just `text`/`subtitle` and let the built-in title
template do it. The composition format (so `html` is written correctly): a single root element

    <div data-composition-id="main" data-width="1280" data-height="720" data-duration="5"> ... </div>

ALWAYS put data-duration="<seconds>" on that root div — it is how HyperFrames knows how long the clip is;
without it the renderer sees "zero duration" and gives up. Build ONE paused GSAP timeline and push it to
window.__timelines (an array). Build it SYNCHRONOUSLY in a <script> at the end of <body> (after the elements
it targets) — do NOT wrap it in a DOMContentLoaded listener, because HyperFrames probes the page before that
listener would fire. Load GSAP with a synchronous <script src> in <head> from
https://cdnjs.cloudflare.com/ajax/libs/gsap/3.12.5/gsap.min.js. Keep everything in the one HTML file.
(If a passed-in composition forgets data-duration, motion_make injects one from the `seconds` argument.)
"""

from __future__ import annotations

import html as _html
import re
import shutil
import time
from pathlib import Path

from . import progs
from .registry import Registry, Risk, Tool, ToolContext, params

GSAP = "https://cdnjs.cloudflare.com/ajax/libs/gsap/3.12.5/gsap.min.js"

EXAMPLE = """<!doctype html>
<html><head><meta charset="utf-8">
<script src="https://cdnjs.cloudflare.com/ajax/libs/gsap/3.12.5/gsap.min.js"></script>
<style>
  html,body{margin:0;background:#0b1020;font-family:Inter,Segoe UI,system-ui,sans-serif}
  #main{position:relative;overflow:hidden}
  .title{position:absolute;left:8%;top:40%;color:#fff;font-size:92px;font-weight:800;opacity:0}
  .sub{position:absolute;left:8%;top:58%;color:#8fb3ff;font-size:36px;opacity:0}
</style></head>
<body>
  <div id="main" data-composition-id="main" data-width="1280" data-height="720" data-duration="4">
    <div class="title">Hameleon</div>
    <div class="sub">everything for your home</div>
  </div>
  <script>
    const tl = gsap.timeline({ paused: true });
    tl.to(".title", { opacity: 1, y: -20, duration: 0.8, ease: "power3.out" }, 0.2)
      .to(".sub",   { opacity: 1, duration: 0.6 }, 0.8)
      .to([".title", ".sub"], { opacity: 0, duration: 0.5 }, 3.5);
    window.__timelines = [tl];
  </script>
</body></html>
"""


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "motion").lower()).strip("-")[:40] or "motion"


def ffmpeg(cfg: dict) -> str | None:
    return progs.find(cfg, "ffmpeg", [r"ffmpeg*\bin\ffmpeg.exe"], ["ffmpeg"])


def node(cfg: dict) -> str | None:
    return progs.find(cfg, "node", [r"nodejs\node.exe"], ["node"])


def runner(cfg: dict) -> list[str] | None:
    """How to run the HyperFrames CLI: the installed `hyperframes` if it's on PATH, else `npx -y hyperframes`."""
    hf = (cfg.get("programs") or {}).get("hyperframes") or shutil.which("hyperframes")
    if hf:
        return [hf]
    npx = shutil.which("npx")
    return [npx, "-y", "hyperframes"] if npx else None


def ready(cfg: dict) -> tuple[bool, str]:
    if not node(cfg):
        return False, "Node.js isn't installed (needs 22+). Install it once: winget install OpenJS.NodeJS."
    if not runner(cfg):
        return False, "HyperFrames isn't installed. Install it once: npm install -g hyperframes."
    if not ffmpeg(cfg):
        return False, "FFmpeg isn't installed (HyperFrames needs it). Install it once: winget install Gyan.FFmpeg."
    return True, ""


def status(ctx: ToolContext) -> dict:
    ok, why = ready(ctx.cfg)
    return {"installed": ok, "why": why, "node": bool(node(ctx.cfg)), "ffmpeg": bool(ffmpeg(ctx.cfg)),
            "hyperframes": bool(runner(ctx.cfg)), "example": EXAMPLE, "folder": str(ctx.workspace / "motion")}


def title_card(text: str, subtitle: str = "", bg: str = "#0b1020", fg: str = "#ffffff", accent: str = "#8fb3ff",
               seconds: float = 5.0, width: int = 1280, height: int = 720) -> str:
    """A ready-made composition: a title (and optional subtitle) that fades in, holds, and fades out."""
    t, s = _html.escape(text or ""), _html.escape(subtitle or "")
    sub_html = f'<div class="sub">{s}</div>' if s else ""
    sub_in = '.to(".sub", { opacity: 1, duration: 0.6 }, 0.8)' if s else ""
    in_end = 1.4 if s else 1.0          # when the fade-ins finish
    fade = 0.5                          # fade-out length
    fade_start = max(in_end, float(seconds) - fade)   # so content ends at `seconds` when there's room
    total = fade_start + fade           # the timeline's real length — what HyperFrames renders
    return f"""<!doctype html>
<html><head><meta charset="utf-8">
<script src="{GSAP}"></script>
<style>
  html,body{{margin:0;background:{bg};font-family:Inter,Segoe UI,system-ui,sans-serif}}
  #main{{position:relative;overflow:hidden}}
  .title{{position:absolute;left:8%;right:8%;top:38%;color:{fg};font-size:92px;font-weight:800;opacity:0;line-height:1.05}}
  .sub{{position:absolute;left:8%;right:8%;top:60%;color:{accent};font-size:36px;opacity:0}}
</style></head>
<body>
  <div id="main" data-composition-id="main" data-width="{int(width)}" data-height="{int(height)}" data-duration="{total:.2f}">
    <div class="title">{t}</div>
    {sub_html}
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
    tl.to(".title", {{ opacity: 1, y: -20, duration: 0.8, ease: "power3.out" }}, 0.2)
      {sub_in}
      .to([".title", ".sub"], {{ opacity: 0, duration: {fade} }}, {fade_start:.2f});
    window.__timelines = [tl];
  </script>
</body></html>
"""


def _ensure_duration(page: str, seconds: float) -> str:
    """HyperFrames needs data-duration on the root div. If a passed-in composition forgot it, add one
    (from the `seconds` argument) so the render doesn't fail with "zero duration"."""
    if re.search(r'data-duration\s*=', page, re.I):
        return page
    m = re.search(r'(<[a-zA-Z][^>]*\bdata-composition-id\b[^>]*?)(\s*/?>)', page)
    if m:
        return page[:m.end(1)] + f' data-duration="{max(0.5, float(seconds)):.2f}"' + page[m.end(1):]
    return page


def render_argv(run_cmd: list[str], comp: Path, out: Path, fps: int = 30) -> list[str]:
    """The HyperFrames CLI call: render one composition file to an MP4 at the given frame rate."""
    return [*run_cmd, "render", "-c", str(comp), "-o", str(out), "--fps", str(int(fps))]


def motion_make(ctx: ToolContext, html: str = "", text: str = "", subtitle: str = "", bg: str = "#0b1020",
                fg: str = "#ffffff", seconds: float = 5.0, width: int = 1280, height: int = 720, fps: int = 30,
                name: str = "motion") -> str:
    ok, why = ready(ctx.cfg)
    if not ok:
        return f"ERROR: {why}"
    page = html.strip() if html and html.strip() else None
    if not page and not (text or "").strip():
        return "ERROR: give me either a full HTML composition (html) or at least some text for a title card."
    if not page:
        page = title_card(text, subtitle, bg, fg, seconds=float(seconds), width=int(width), height=int(height))
    else:
        page = _ensure_duration(page, float(seconds))
    folder = ctx.workspace / "motion"
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{_slug(name)}"
    comp = folder / f"{stem}.html"
    comp.write_text(page, encoding="utf-8")
    out = folder / f"{stem}.mp4"
    run_cmd = runner(ctx.cfg)
    # HyperFrames (Node) prints UTF-8 regardless of the Windows console code page — decode it as UTF-8
    # so its messages (and any error we surface) aren't mojibake.
    code, log = progs.run(render_argv(run_cmd, comp, out, fps=int(fps)), timeout=900, cwd=str(folder),
                          stopped=ctx.stopped, encoding="utf-8")
    if code != 0 or not out.exists():
        errs = [ln for ln in log.splitlines() if re.search(r"error|fail|cannot|not found", ln, re.I)]
        return f"ERROR: HyperFrames couldn't render it: {' | '.join(errs[-4:]) or progs.tail(log, 500)}"
    mb = out.stat().st_size / 1024 / 1024
    return f"Made {out} ({int(width)}x{int(height)}, {int(fps)} fps, {mb:.1f} MB). It's in the Motion folder."


def _risk(a: dict, ctx: ToolContext) -> Risk:
    # The composition is run in a headless browser; a page that reaches out to files or the network beyond
    # the GSAP CDN is worth a glance first.
    page = str(a.get("html", ""))
    risky = re.search(r"file://|fetch\(|XMLHttpRequest|require\(|import\s", page) or re.search(
        r'src\s*=\s*["\'](?!https://cdnjs\.cloudflare\.com)', page)
    return Risk.CONFIRM if risky else Risk.SAFE


def register(reg: Registry) -> None:
    reg.add(Tool("motion_make", "Make a short animated video (title card, lower-third, logo sting, kinetic text, "
                 "simple explainer) from HTML + CSS + a GSAP timeline, rendered to MP4 (no graphics card needed). "
                 "Pass a full composition as `html`, or just `text` (and optional `subtitle`) for a ready-made title "
                 "card. Set seconds, width, height, fps, colours.",
                 params([], html={"type": "string", "description": "a complete HTML composition (see the tool's example); "
                                   "leave empty to use the title-card template"},
                        text={"type": "string", "description": "title text for the template"},
                        subtitle={"type": "string"}, bg={"type": "string"}, fg={"type": "string"},
                        seconds={"type": "number"}, width={"type": "integer"}, height={"type": "integer"},
                        fps={"type": "integer"}, name={"type": "string"}),
                 motion_make, risk_fn=_risk,
                 describe=lambda a: f"Render a motion-graphics clip ({a.get('name') or a.get('text') or 'motion'})"))
