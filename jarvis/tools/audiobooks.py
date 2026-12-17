"""Audiobooks: turn an ebook (EPUB, PDF, MOBI, TXT, DOCX...) into an audiobook with ebook2audiobook, and keep the
results in Music\\Audiobooks, the folder the audiobookshelf server (Apps > Business apps) plays from.

A whole book takes hours on the processor (his graphics card has no PyTorch support on Windows), so it
runs in the background as its own program: `audiobook make` starts it and comes back at once, `status`
shows how far it got, `stop` ends it. ebook2audiobook comes from a folder (git clone of
DrewThomasson/ebook2audiobook, programs.ebook2audiobook in config.yaml points at it) or from Docker
(image athomasson2/ebook2audiobook:cpu) when Docker Desktop is there.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from .registry import Registry, Tool, ToolContext, params

BOOKS = {".epub", ".pdf", ".mobi", ".azw3", ".fb2", ".txt", ".docx", ".rtf", ".odt", ".html", ".htm", ".lit", ".cbz"}
LANGS = {"en": "eng", "english": "eng", "bg": "bul", "bulgarian": "bul", "de": "deu", "it": "ita", "ru": "rus", "es": "spa",
         "fr": "fra", "el": "ell", "tr": "tur", "ro": "ron"}
ENGINES = ["", "xtts", "vits", "fairseq", "bark", "tacotron", "yourtts"]


def library(ctx: ToolContext) -> Path:
    p = (ctx.cfg.get("audiobooks") or {}).get("folder")
    return Path(p) if p else Path.home() / "Music" / "Audiobooks"


def tool_dir(cfg: dict) -> Path | None:
    p = (cfg.get("programs") or {}).get("ebook2audiobook")
    cands = [Path(p)] if p else [Path.home() / "ebook2audiobook", Path.home() / "Documents" / "GitHub" / "ebook2audiobook",
                                 Path.home() / "Desktop" / "ebook2audiobook", Path("C:/ebook2audiobook")]
    for c in cands:
        if (c / "app.py").is_file():
            return c
    return None


def _state_path(ctx: ToolContext) -> Path:
    return ctx.data_dir / "audiobooks" / "jobs.json"


def _load(ctx: ToolContext) -> list[dict]:
    try:
        return json.loads(_state_path(ctx).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save(ctx: ToolContext, jobs: list[dict]) -> None:
    p = _state_path(ctx)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(jobs[-30:], ensure_ascii=False, indent=1), encoding="utf-8")


def _alive(pid: int) -> bool:
    try:
        import psutil

        return psutil.pid_exists(pid) and psutil.Process(pid).status() != "zombie"
    except Exception:
        return False


def _progress(log: Path) -> str:
    try:
        with log.open("rb") as f:
            f.seek(max(0, log.stat().st_size - 6000))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    hits = re.findall(r"(\d{1,3}(?:\.\d+)?)\s?%", tail)
    line = [ln.strip() for ln in re.split(r"[\r\n]+", tail) if ln.strip()][-1:] or [""]
    return (f"{hits[-1]}% " if hits else "") + line[0][-160:]


def jobs_view(ctx: ToolContext) -> list[dict]:
    out = []
    for j in _load(ctx):
        j = dict(j)
        j["running"] = bool(j.get("pid")) and _alive(int(j["pid"])) and not j.get("ended")
        j["progress"] = _progress(Path(j["log"])) if j.get("log") else ""
        out.append(j)
    return out


def status(ctx: ToolContext) -> dict:
    lib = library(ctx)
    books = []
    if lib.is_dir():
        for p in sorted(lib.rglob("*"), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True):
            if p.suffix.lower() in (".m4b", ".mp3", ".m4a", ".flac", ".ogg") and len(books) < 40:
                books.append({"path": str(p), "name": p.name, "size": p.stat().st_size, "mtime": p.stat().st_mtime})
    d = tool_dir(ctx.cfg)
    return {"tool": str(d) if d else "", "docker": bool(shutil.which("docker")), "library": str(lib), "books": books,
            "jobs": jobs_view(ctx)[::-1]}


def audiobook(ctx: ToolContext, action: str = "status", path: str = "", language: str = "en", voice: str = "",
              engine: str = "", fmt: str = "m4b") -> str:
    if action == "status":
        jobs = jobs_view(ctx)
        if not jobs:
            return f"No audiobooks made yet. They go to {library(ctx)}."
        return "\n".join(f"{Path(j['book']).name}: " + ("WORKING " + j["progress"] if j["running"] else
                         ("stopped" if j.get("ended") == "stopped" else "finished or ended")) + f" (started {j['started']})"
                         for j in jobs[-8:]) + f"\nFinished books are in {library(ctx)}."
    if action == "stop":
        jobs, n = _load(ctx), 0
        for j in jobs:
            if j.get("pid") and _alive(int(j["pid"])) and not j.get("ended"):
                try:
                    import psutil

                    p = psutil.Process(int(j["pid"]))
                    for c in p.children(recursive=True):
                        c.kill()
                    p.kill()
                except Exception:
                    pass
                j["ended"] = "stopped"
                n += 1
        _save(ctx, jobs)
        return f"Stopped {n} audiobook job(s)." if n else "No audiobook is being made right now."
    if action != "make":
        return "ERROR: action is make, status or stop."
    src = ctx.resolve(path)
    if not src.is_file() or src.suffix.lower() not in BOOKS:
        return f"ERROR: give an ebook file ({', '.join(sorted(BOOKS))}); {src} isn't one."
    lang = LANGS.get(language.lower().strip(), language.lower().strip() or "eng")
    out_dir = library(ctx) / re.sub(r'[<>:"/\\|?*]+', " ", src.stem).strip()[:80]
    out_dir.mkdir(parents=True, exist_ok=True)
    logs = ctx.data_dir / "audiobooks"
    logs.mkdir(parents=True, exist_ok=True)
    log = logs / f"{time.strftime('%Y%m%d-%H%M%S')}.log"
    extra = ["--language", lang, "--output_format", fmt if fmt in ("m4b", "mp3", "m4a", "flac", "wav", "ogg") else "m4b"]
    if engine and engine.lower() in ENGINES:
        extra += ["--tts_engine", engine.upper()]
    if voice:
        v = ctx.resolve(voice)
        if not v.is_file():
            return f"ERROR: there is no voice sample {v}."
    d = tool_dir(ctx.cfg)
    if d:
        launcher = d / ("ebook2audiobook.cmd" if os.name == "nt" else "ebook2audiobook.command")
        argv = ([str(launcher)] if launcher.is_file() else ["python", "app.py"]) + ["--headless", "--ebook", str(src),
                                                                                    "--output_dir", str(out_dir), "--device", "CPU"] + extra
        if voice:
            argv += ["--voice", str(ctx.resolve(voice))]
        cwd = str(d)
    elif shutil.which("docker"):
        argv = ["docker", "run", "--rm", "-v", f"{src.parent}:/in:ro", "-v", f"{out_dir}:/out", "athomasson2/ebook2audiobook:cpu",
                "--headless", "--ebook", f"/in/{src.name}", "--output_dir", "/out", "--device", "CPU"] + extra
        if voice:
            vv = ctx.resolve(voice)
            argv[5:5] = ["-v", f"{vv.parent}:/voice:ro"]
            argv += ["--voice", f"/voice/{vv.name}"]
        cwd = str(out_dir)
    else:
        return ("ERROR: ebook2audiobook isn't on this PC yet (a clone of github.com/DrewThomasson/ebook2audiobook, or "
                "Docker Desktop for its image).")
    flags = (subprocess.CREATE_NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)) if os.name == "nt" else 0
    with log.open("wb") as lf:
        proc = subprocess.Popen(argv, cwd=cwd, stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                creationflags=flags, start_new_session=os.name != "nt")
    jobs = _load(ctx)
    jobs.append({"book": str(src), "out": str(out_dir), "log": str(log), "pid": proc.pid, "language": lang,
                 "started": time.strftime("%d.%m %H:%M")})
    _save(ctx, jobs)
    return (f"Started making the audiobook of {src.name} ({lang}) in the background. A book takes hours on the "
            f"processor; ask for the audiobook status any time. It will be in {out_dir}, and audiobookshelf "
            "shows it after a library scan.")


def register(reg: Registry) -> None:
    reg.add(Tool("audiobook", "Turn an ebook into an audiobook (ebook2audiobook, runs in the background for hours): "
                 "action make (path = the ebook, language en/bg/..., optional voice = a short WAV to clone, engine "
                 "xtts/vits/fairseq/...), status, stop. Results go to Music\\Audiobooks, which audiobookshelf plays.",
                 params(["action"], action={"type": "string", "enum": ["make", "status", "stop"]}, path={"type": "string"},
                        language={"type": "string"}, voice={"type": "string"}, engine={"type": "string", "enum": ENGINES},
                        fmt={"type": "string", "enum": ["m4b", "mp3"]}),
                 audiobook, describe=lambda a: f"Audiobook: {a.get('action')} {Path(str(a.get('path', ''))).name}".strip()))
