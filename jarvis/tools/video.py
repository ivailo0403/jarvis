"""Video editing with FFmpeg, subtitles with faster-whisper, downloads with yt-dlp. All on this PC.

One tool with a handful of actions, so a small local model has little to read. Every action writes
a new file and never changes or overwrites the original, which is why nothing here asks first.
New files go next to the video, or into <workspace>/videos when the video is outside your folders.
FFmpeg is looked for in the config (video.ffmpeg), then in tools/ffmpeg, then on the PATH.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

from ..config import PROJECT_DIR
from .registry import Registry, Tool, ToolContext, params

VIDEO = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg", ".ts", ".mts", ".3gp", ".gif"}
AUDIO = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma"}
FORMATS = ("mp4", "mov", "mkv", "webm", "gif", "mp3", "wav", "m4a")
ACTIONS = ("info", "cut", "remove", "join", "convert", "shrink", "music", "subtitles", "reshape", "speed", "frame")
SHAPES = {"vertical": (1080, 1920), "square": (1080, 1080), "wide": (1920, 1080)}
LONGEST = 2 * 3600  # seconds one FFmpeg run may take
X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]  # on the processor: the brain has the graphics card
AAC = ["-c:a", "aac", "-b:a", "192k"]
FAST = ["-movflags", "+faststart"]
SAFE_IN = ["-protocol_whitelist", "file"]  # a media file can't make FFmpeg fetch something else


class VideoError(Exception):
    """A message for the model: what is wrong and what to do about it."""


# ---- running FFmpeg ----------------------------------------------------------
def _find(ctx: ToolContext, name: str) -> str:
    exe = name + (".exe" if os.name == "nt" else "")
    configured = (ctx.cfg.get("video") or {}).get("ffmpeg")
    places = [Path(configured).expanduser().parent / exe] if configured else []
    places += sorted((PROJECT_DIR / "tools" / "ffmpeg").glob(f"**/{exe}"))
    for p in places:
        if p.is_file():
            return str(p)
    found = shutil.which(name)
    if not found:
        raise VideoError(f"{name} isn't installed. It belongs in {PROJECT_DIR / 'tools' / 'ffmpeg'}.")
    return found


def _run(ctx: ToolContext, args: list[str], cwd: str | None = None) -> None:
    """Run FFmpeg quietly at low priority, so the PC stays usable. If the context has a `stopped`
    function, it is asked while FFmpeg works, so the Stop button can end a long job."""
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    stopped = getattr(ctx, "stopped", None)
    with tempfile.TemporaryFile() as err:
        p = subprocess.Popen([_find(ctx, "ffmpeg"), "-hide_banner", "-nostdin", "-y", "-loglevel", "error", *args],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err, cwd=cwd, creationflags=flags)
        end, why = time.monotonic() + LONGEST, ""
        while p.poll() is None:
            if callable(stopped) and stopped():
                why = "Stopped by the user."
            elif time.monotonic() > end:
                why = f"This took more than {LONGEST // 3600} hours, so I stopped it."
            if why:
                p.kill()
                p.wait()
                raise VideoError(why)
            time.sleep(0.05)
        if p.returncode:
            err.seek(0)
            lines = err.read().decode("utf-8", "replace").strip().splitlines()
            raise VideoError("FFmpeg couldn't do this: " + " / ".join(lines[-3:])[:500])


def probe(ctx: ToolContext, path: Path) -> dict:
    """Length, size and streams of a media file."""
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    r = subprocess.run([_find(ctx, "ffprobe"), "-v", "error", *SAFE_IN, "-print_format", "json", "-show_format", "-show_streams", str(path)],
                       capture_output=True, timeout=60, creationflags=flags)
    try:
        d = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        d = {}
    streams = d.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v and not a:
        raise VideoError(f"{path.name} isn't a video or sound file I can read.")
    w, h = (int(v.get("width") or 0), int(v.get("height") or 0)) if v else (0, 0)
    turn = next((abs(int(x["rotation"])) for x in (v or {}).get("side_data_list") or [] if "rotation" in x), 0)
    if turn % 180 == 90:  # filmed with the phone upright
        w, h = h, w
    num, _, den = str((v or {}).get("avg_frame_rate") or "0/1").partition("/")
    fps = float(num) / float(den) if float(den or 0) else 0.0
    length = (d.get("format") or {}).get("duration") or (v or a).get("duration") or 0
    return {"seconds": float(length), "width": w, "height": h, "fps": fps if 1 <= fps <= 240 else 30.0,
            "video": v and v.get("codec_name"), "audio": a and a.get("codec_name"), "bytes": path.stat().st_size}


# ---- arguments ---------------------------------------------------------------
def seconds(value, what: str = "time") -> float:
    """'1:23', '00:01:23.5', '83', 83 or '83s' -> seconds."""
    text = str(value).strip().lower().replace(",", ".").removesuffix("s").strip()
    if not re.fullmatch(r"(\d+:){0,2}\d+(\.\d+)?", text):
        raise VideoError(f"I can't read the {what} {value!r}. Give it as minutes:seconds, like 1:23, or as seconds.")
    total = 0.0
    for part in text.split(":"):
        total = total * 60 + float(part)
    return total


def clock(s: float) -> str:
    """83.5 -> '1:23.5'"""
    tenths = round(s * 10)
    h, m, t = tenths // 36000, tenths % 36000 // 600, tenths % 600
    rest = f"{t // 10:02d}" + (f".{t % 10}" if t % 10 else "")
    return f"{h}:{m:02d}:{rest}" if h else f"{m}:{rest}"


def _private(ctx: ToolContext, p: Path) -> bool:
    return any(p == d or d in p.parents for d in (PROJECT_DIR.resolve(), ctx.data_dir.resolve()))


def _by_name(ctx: ToolContext, p: Path, kinds: set[str]) -> Path:
    """People say "the video called holiday": find it without its ending, or on the Desktop or in Downloads."""
    def same(f: Path) -> bool:
        return f.suffix.lower() in kinds and wanted in (f.name.lower(), f.stem.lower()) and f.is_file()

    wanted = p.name.lower()
    for folders in ([p.parent], [ctx.workspace, ctx.workspace / "videos", *ctx.allowed_roots]):
        found = []
        for d in dict.fromkeys(folders):
            try:
                found += [f for f in d.iterdir() if same(f)]
            except OSError:  # no such folder, or not ours to look in
                continue
        if len(found) == 1 and not _private(ctx, found[0].resolve()):
            return found[0]
        if found:
            raise VideoError("Which one? " + ", ".join(str(f) for f in found[:6]))
    raise VideoError(f"There is no file at {p}. Use search_files to find it.")


def _source(ctx: ToolContext, path, kinds: set[str], what: str = "video") -> Path:
    if not path:
        raise VideoError(f"Which {what}? Give its path.")
    p = ctx.resolve(str(path))
    if _private(ctx, p):
        raise VideoError("JARVIS's own folders are off limits.")
    if not p.is_file():
        p = _by_name(ctx, p, kinds)
    if p.suffix.lower() not in kinds:
        raise VideoError(f"{p.name} isn't a {what} file.")
    return p


def _target(ctx: ToolContext, src: Path, output, tag: str, ext: str) -> Path:
    """Where the new file goes. Never an existing file: a number is added instead."""
    home = src.parent if ctx.inside_roots(src) else ctx.workspace / "videos"
    if output:
        wanted = Path(str(output)).expanduser()
        p = home / wanted.name if not wanted.is_absolute() and wanted.parent == Path(".") else ctx.resolve(str(wanted))
        if p.is_dir():
            p = p / f"{src.stem}-{tag}"
        elif p.suffix.lower() in VIDEO | AUDIO | {".png", ".jpg", ".srt"}:
            p = p.with_name(p.stem)
        p = p.with_name(p.name + ext)
    else:
        p = home / f"{src.stem}-{tag}{ext}"
    if not ctx.inside_roots(p) or _private(ctx, p.resolve()):
        raise VideoError("New files can only be saved in your own folders (Documents, Desktop, Downloads).")
    p.parent.mkdir(parents=True, exist_ok=True)
    first, n = p, 2
    while p.exists():
        p = first.with_name(f"{first.stem}-{n}{ext}")
        n += 1
    return p


def _make(ctx: ToolContext, out: Path, args: list[str], cwd: str | None = None) -> None:
    """Build the file under a temporary name, so a failed or stopped run leaves nothing half-done."""
    part = out.with_name(f".{out.stem}.part{out.suffix}")
    try:
        _run(ctx, [*args, str(part)], cwd=cwd)
        part.replace(out)
    finally:
        part.unlink(missing_ok=True)


def _in(path: Path, *before: str) -> list[str]:
    return [*SAFE_IN, *before, "-i", str(path)]


def _size(n: int) -> str:
    return f"{n / 1e6:.1f} MB" if n >= 1e5 else f"{max(1, round(n / 1e3))} KB"


def _done(ctx: ToolContext, out: Path, did: str) -> str:
    i = probe(ctx, out)
    picture = f"{i['width']}x{i['height']}, " if i["video"] else ""
    return f"{did} Saved {out} ({clock(i['seconds'])}, {picture}{_size(i['bytes'])})."


def _look(ctx: ToolContext, p: Path) -> dict:
    """probe(), for actions that need a picture."""
    i = probe(ctx, p)
    if not i["video"]:
        raise VideoError(f"{p.name} has no picture, only sound.")
    return i


# ---- the actions -------------------------------------------------------------
def _info(ctx, a):
    p = _source(ctx, a.get("path"), VIDEO | AUDIO)
    i = probe(ctx, p)
    picture = f"{i['width']}x{i['height']}, {i['fps']:.3g} frames/s, {i['video']}" if i["video"] else "no picture"
    return f"{p}\nLength {clock(i['seconds'])}, {_size(i['bytes'])}, {picture}, sound: {i['audio'] or 'none'}"


def _span(a: dict, length: float) -> tuple[float, float]:
    given = {k: a[k] for k in ("start", "end") if a.get(k) not in (None, "")}
    if not given:
        raise VideoError("From when to when? Give start, end or both, like 0:10 and 1:30.")
    start = seconds(given["start"], "start") if "start" in given else 0.0
    end = min(length, seconds(given["end"], "end")) if "end" in given else length
    if start >= length:
        raise VideoError(f"The video is only {clock(length)} long.")
    if end <= start:
        raise VideoError("The end has to be later than the start.")
    return start, end


def _cut(ctx, a):
    p = _source(ctx, a.get("path"), VIDEO | AUDIO)
    i = probe(ctx, p)
    start, end = _span(a, i["seconds"])
    out = _target(ctx, p, a.get("output"), "cut", ".mp4" if i["video"] else ".mp3")
    codec = ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", *X264, *AAC, *FAST] if i["video"] else ["-c:a", "libmp3lame", "-q:a", "2"]
    streams = ["-map", "0:v:0", "-map", "0:a:0?"] if i["video"] else ["-map", "0:a:0"]
    _make(ctx, out, [*_in(p, "-ss", f"{start:.3f}"), "-t", f"{end - start:.3f}", *streams, *codec])
    return _done(ctx, out, f"Kept {clock(start)} to {clock(end)}.")


def _remove(ctx, a):
    p = _source(ctx, a.get("path"), VIDEO)
    i = _look(ctx, p)
    start, end = _span(a, i["seconds"])
    parts = [(s, e) for s, e in ((0.0, start), (end, i["seconds"])) if e - s > 0.05]
    if not parts:
        raise VideoError("That would remove the whole video.")
    graph, pads = [], ""
    for n, (s, e) in enumerate(parts):
        graph.append(f"[0:v:0]trim={s:.3f}:{e:.3f},setpts=PTS-STARTPTS,scale=trunc(iw/2)*2:trunc(ih/2)*2[v{n}]")
        pads += f"[v{n}]"
        if i["audio"]:
            graph.append(f"[0:a:0]atrim={s:.3f}:{e:.3f},asetpts=PTS-STARTPTS[a{n}]")
            pads += f"[a{n}]"
    graph.append(f"{pads}concat=n={len(parts)}:v=1:a={1 if i['audio'] else 0}[v]{'[a]' if i['audio'] else ''}")
    out = _target(ctx, p, a.get("output"), "shorter", ".mp4")
    _make(ctx, out, [*_in(p), "-filter_complex", ";".join(graph), "-map", "[v]", *(["-map", "[a]", *AAC] if i["audio"] else []), *X264, *FAST])
    return _done(ctx, out, f"Took out {clock(start)} to {clock(end)}.")


def _join(ctx, a):
    files = [_source(ctx, x, VIDEO) for x in a.get("paths") or []]
    if len(files) < 2:
        raise VideoError("Give at least two videos in paths, in the order they should play.")
    infos = [_look(ctx, f) for f in files]
    w, h = (x - x % 2 for x in (infos[0]["width"], infos[0]["height"]))  # everything takes the first video's shape
    fps = min(60.0, infos[0]["fps"])
    args, graph, pads = [], [], ""
    for n, (f, i) in enumerate(zip(files, infos)):
        args += _in(f)
        graph.append(f"[{n}:v:0]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                     f"fps={fps:.3f},format=yuv420p[v{n}]")
        sound = f"[{n}:a:0]aresample=48000,aformat=channel_layouts=stereo,apad" if i["audio"] else "anullsrc=r=48000:cl=stereo"
        graph.append(f"{sound},atrim=0:{i['seconds']:.3f},asetpts=PTS-STARTPTS[a{n}]")
        pads += f"[v{n}][a{n}]"
    graph.append(f"{pads}concat=n={len(files)}:v=1:a=1[v][a]")
    out = _target(ctx, files[0], a.get("output"), "joined", ".mp4")
    _make(ctx, out, [*args, "-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]", *X264, *AAC, *FAST])
    return _done(ctx, out, f"Joined {len(files)} videos.")


def _convert(ctx, a):
    p = _source(ctx, a.get("path"), VIDEO | AUDIO)
    to = str(a.get("format") or "mp4").lower().lstrip(".")
    if to not in FORMATS:
        raise VideoError(f"I can convert to {', '.join(FORMATS)}.")
    i = probe(ctx, p) if to in ("mp3", "wav", "m4a") else _look(ctx, p)
    if to in ("mp3", "wav", "m4a"):
        if not i["audio"]:
            raise VideoError(f"{p.name} has no sound.")
        args = ["-map", "0:a:0", "-vn", *{"mp3": ["-c:a", "libmp3lame", "-q:a", "2"], "wav": ["-c:a", "pcm_s16le"], "m4a": AAC}[to]]
    elif to == "gif":
        args = ["-filter_complex", "[0:v:0]fps=12,scale='min(640,iw)':-2:flags=lanczos,split[x][y];[x]palettegen[p];[y][p]paletteuse", "-an"]
    else:
        args = ["-map", "0:v:0", "-map", "0:a:0?"]
        if to == "webm":
            args += ["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-row-mt", "1", "-cpu-used", "4", "-c:a", "libopus"]
        elif i["video"] == "h264" and i["audio"] in (None, "aac", "mp3"):
            args += ["-c", "copy"]  # only the container changes: instant, no loss
        else:
            args += ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", *X264, *AAC]
        args += FAST if to in ("mp4", "mov") else []
    out = _target(ctx, p, a.get("output"), "converted", f".{to}")
    _make(ctx, out, [*_in(p), *args])
    return _done(ctx, out, f"Converted to {to}.")


def _shrink(ctx, a):
    p = _source(ctx, a.get("path"), VIDEO)
    i = _look(ctx, p)
    out = _target(ctx, p, a.get("output"), "small", ".mp4")
    fit = "scale=-2:'min({},trunc(ih/2)*2)'"
    common = [*_in(p), "-map", "0:v:0", "-c:v", "libx264", "-preset", "medium", "-pix_fmt", "yuv420p"]
    if not a.get("size_mb"):
        _make(ctx, out, [*common, "-map", "0:a:0?", "-vf", fit.format(1080), "-crf", "28", "-c:a", "aac", "-b:a", "96k", *FAST])
        return _done(ctx, out, f"Made it smaller, from {_size(i['bytes'])}.")
    limit = float(a["size_mb"]) * 1e6
    if limit <= 0:
        raise VideoError("size_mb has to be more than 0.")
    if i["bytes"] <= limit:
        return f"{p.name} is already {_size(i['bytes'])}, so there is nothing to do."
    total = limit * 8 / 1000 / max(i["seconds"], 0.1) * 0.95  # kbit/s, with room for the container
    sound = 0 if not i["audio"] else 128 if total > 1500 else 64 if total > 300 else 32
    for _ in range(3):
        picture = total - sound
        if picture < 60:
            raise VideoError(f"{clock(i['seconds'])} of video can't fit in {a['size_mb']} MB and still be watchable. "
                             "Cut it shorter or allow more MB.")
        height = 360 if picture < 500 else 480 if picture < 1000 else 720 if picture < 2500 else 1080
        with tempfile.TemporaryDirectory(prefix="jarvis-video-") as tmp:
            passes = [*common, "-vf", fit.format(height), "-b:v", f"{picture:.0f}k", "-passlogfile", str(Path(tmp) / "pass")]
            _run(ctx, [*passes, "-pass", "1", "-an", "-f", "null", os.devnull])
            out.unlink(missing_ok=True)  # only ever our own, slightly too big, earlier try
            _make(ctx, out, [*passes, "-pass", "2", *(["-map", "0:a:0", "-c:a", "aac", "-b:a", f"{sound}k"] if sound else []), *FAST])
        if out.stat().st_size <= limit:
            return _done(ctx, out, f"Made it smaller, from {_size(i['bytes'])}, to fit {a['size_mb']} MB.")
        total *= limit / out.stat().st_size * 0.97
    return _done(ctx, out, f"This is as small as I could get it; it is still over {a['size_mb']} MB.")


def _music(ctx, a):
    p = _source(ctx, a.get("path"), VIDEO)
    m = _source(ctx, a.get("audio"), AUDIO | VIDEO, "music")
    i = _look(ctx, p)
    if not probe(ctx, m)["audio"]:
        raise VideoError(f"{m.name} has no sound.")
    volume = 0.25 if i["audio"] else 1.0  # under the video's own sound, or on its own
    if a.get("volume") not in (None, ""):
        volume = float(a["volume"])
        volume = min(2.0, max(0.0, volume / 100 if volume > 2 else volume))  # 30 means 30%
    length = i["seconds"]
    graph = (f"[1:a:0]aresample=48000,aformat=channel_layouts=stereo,volume={volume:.3f},atrim=0:{length:.3f},"
             f"afade=t=out:st={max(0.0, length - 2):.3f}:d={min(2.0, length):.3f}[m]")
    if i["audio"]:
        graph += (";[0:a:0]aresample=48000,aformat=channel_layouts=stereo,apad[o];"
                  "[o][m]amix=inputs=2:duration=shortest:normalize=0,alimiter=limit=0.97:level=0[a]")
    picture = ["-c:v", "copy"] if i["video"] in ("h264", "hevc") else X264
    out = _target(ctx, p, a.get("output"), "music", ".mp4")
    _make(ctx, out, [*_in(p), *_in(m, "-stream_loop", "-1"), "-filter_complex", graph, "-map", "0:v:0", "-map", "[a]" if i["audio"] else "[m]",
                     *picture, *AAC, "-t", f"{length:.3f}", *FAST])
    return _done(ctx, out, f"Added {m.name} at {volume:.0%} volume{', under the original sound' if i['audio'] else ''}.")


def _hear(ctx: ToolContext, wav: Path, language: str | None) -> tuple[list[tuple[float, float, str]], str]:
    """Every word with its times, and the language."""
    import wave

    import numpy as np
    from faster_whisper import WhisperModel

    with wave.open(str(wav)) as w:
        sound = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    model = str(((ctx.cfg.get("voice") or {}).get("stt") or {}).get("model") or "small")
    if model.startswith("large") or model.endswith(".en"):  # too slow on the processor / English only
        model = "small"
    segments, info = WhisperModel(model, device="cpu", compute_type="int8").transcribe(
        sound, language=language, vad_filter=True, word_timestamps=True)
    return [(w.start, w.end, w.word) for s in segments for w in s.words or []], info.language


def captions(words: list[tuple[float, float, str]], width: int = 42) -> list[tuple[float, float, str]]:
    """Group words into captions of at most two lines. A new one starts after a pause or a sentence;
    a long sentence is halved, at a comma if there is one near the middle, so no word is left alone."""
    phrases: list[list] = []
    for w in words:
        last = phrases[-1] if phrases else None
        said = "".join(x[2] for x in last).strip() if last else ""
        if not last or w[0] - last[-1][1] > 0.8 or (said[-1:] in (".", "?", "!", "…") and len(said) > 20):
            phrases.append([w])
        else:
            last.append(w)

    def halves(ws: list) -> list[list]:
        size = sum(len(x[2]) for x in ws)
        if len(ws) < 2 or (size <= width * 2 and ws[-1][1] - ws[0][0] <= 6):
            return [ws]
        best, so_far = (float("inf"), 1), 0
        for n, x in enumerate(ws[:-1], 1):
            so_far += len(x[2])
            off = abs(so_far - size / 2) - (size / 5 if x[2].rstrip()[-1:] in (",", ";", ":") else 0)
            best = min(best, (off, n))
        return halves(ws[:best[1]]) + halves(ws[best[1]:])

    out = [(ws[0][0], ws[-1][1], "".join(x[2] for x in ws).strip()) for p in phrases for ws in halves(p)]
    shown = []
    for n, (s, e, t) in enumerate(out):
        e = max(e, s + 0.8)  # long enough to read
        if n + 1 < len(out):
            e = min(e, out[n + 1][0])
        if len(t) > width:  # break near the middle
            cut = min((k for k, ch in enumerate(t) if ch == " "), key=lambda k: abs(k - len(t) / 2), default=0)
            t = t[:cut] + "\n" + t[cut + 1:] if cut else t
        shown.append((s, e, t))
    return shown


def srt_text(items: list[tuple[float, float, str]]) -> str:
    def stamp(s: float) -> str:
        ms = round(s * 1000)
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"

    return "\n".join(f"{n}\n{stamp(s)} --> {stamp(e)}\n{t}\n" for n, (s, e, t) in enumerate(items, 1))


def _subtitles(ctx, a):
    p = _source(ctx, a.get("path"), VIDEO | AUDIO)
    i = probe(ctx, p)
    if not i["audio"]:
        raise VideoError(f"{p.name} has no sound to make subtitles from.")
    with tempfile.TemporaryDirectory(prefix="jarvis-video-") as tmp:
        wav = Path(tmp) / "sound.wav"
        _run(ctx, [*_in(p), "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)])
        words, language = _hear(ctx, wav, str(a.get("language") or "").strip().lower() or None)
        items = captions(words, 28 if i["video"] and i["height"] > i["width"] else 42)  # shorter lines on a phone
        if not items:
            raise VideoError("I heard no speech in it.")
        srt = _target(ctx, p, a.get("output"), "subtitles", ".srt")
        srt.write_text(srt_text(items), encoding="utf-8")
        first = " ".join(t for _, _, t in items[:3]).replace("\n", " ")[:160]
        heard = f"Language heard: {language}. {len(items)} captions, starting: {first!r}."
        if not i["video"] or a.get("burn") is False:
            return f"Saved subtitles {srt}. {heard}"
        shutil.copyfile(srt, Path(tmp) / "s.srt")  # a plain name: this filter can't take a Windows path
        upright = i["height"] > i["width"]
        style = f"Fontname=Arial,Fontsize={11 if upright else 18},Outline=1.2,Shadow=0,MarginV={45 if upright else 20}"
        out = _target(ctx, p, a.get("output"), "subtitled", ".mp4")
        _make(ctx, out, [*_in(p), "-map", "0:v:0", "-map", "0:a:0", "-vf",
                         f"scale=trunc(iw/2)*2:trunc(ih/2)*2,subtitles=s.srt:force_style='{style}'", *X264, *AAC, *FAST], cwd=tmp)
    return _done(ctx, out, f"Put subtitles in the picture (also saved as {srt.name}). {heard}")


def _reshape(ctx, a):
    p = _source(ctx, a.get("path"), VIDEO)
    _look(ctx, p)
    shape = str(a.get("shape") or "vertical").lower()
    if shape not in SHAPES:
        raise VideoError(f"shape is one of {', '.join(SHAPES)}.")
    w, h = SHAPES[shape]
    cover = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    if a.get("fill") == "crop":
        graph, how = f"[0:v:0]{cover},setsar=1[v]", "The edges that didn't fit are cut off."
    else:
        graph = (f"[0:v:0]split[x][y];[x]{cover},boxblur=24:2[b];[y]scale={w}:{h}:force_original_aspect_ratio=decrease[f];"
                 "[b][f]overlay=(W-w)/2:(H-h)/2,setsar=1[v]")
        how = "The whole picture is kept, on a blurred background."
    out = _target(ctx, p, a.get("output"), shape, ".mp4")
    _make(ctx, out, [*_in(p), "-filter_complex", graph, "-map", "[v]", "-map", "0:a:0?", *X264, *AAC, *FAST])
    return _done(ctx, out, f"Made it {shape}. {how}")


def _speed(ctx, a):
    p = _source(ctx, a.get("path"), VIDEO)
    i = _look(ctx, p)
    k = float(a.get("speed") or 0)
    if not 0.25 <= k <= 8 or k == 1:
        raise VideoError("speed goes from 0.25 (slow) to 8 (fast); 2 is twice as fast.")
    out = _target(ctx, p, a.get("output"), f"{k:g}x", ".mp4")
    tempo = f"atempo=0.5,atempo={k / 0.5:.4f}" if k < 0.5 else f"atempo={k:.4f}"
    _make(ctx, out, [*_in(p), "-map", "0:v:0", "-map", "0:a:0?", "-vf",
                     f"setpts=PTS/{k:.4f},fps={min(60.0, i['fps']):.3f},scale=trunc(iw/2)*2:trunc(ih/2)*2",
                     *(["-af", tempo] if i["audio"] else []), *X264, *AAC, *FAST])
    return _done(ctx, out, f"Plays {k:g} times as fast.")


def _frame(ctx, a):
    p = _source(ctx, a.get("path"), VIDEO)
    i = _look(ctx, p)
    at = seconds(a["start"]) if a.get("start") not in (None, "") else i["seconds"] / 2
    at = max(0.0, min(at, i["seconds"] - 0.1))
    out = _target(ctx, p, a.get("output"), "picture", ".png")
    _make(ctx, out, [*_in(p, "-ss", f"{at:.3f}"), "-map", "0:v:0", "-frames:v", "1", "-update", "1"])
    return f"Saved the picture at {clock(at)} as {out}."


DO = {"info": _info, "cut": _cut, "remove": _remove, "join": _join, "convert": _convert, "shrink": _shrink, "music": _music,
      "subtitles": _subtitles, "reshape": _reshape, "speed": _speed, "frame": _frame}


def video(ctx: ToolContext, action: str, **a) -> str:
    if action not in DO:
        return f"ERROR: action is one of {', '.join(ACTIONS)}."
    try:
        return DO[action](ctx, a)
    except VideoError as e:
        return f"ERROR: {e}"


# ---- downloads ---------------------------------------------------------------
def public_url(url: str) -> bool:
    """A normal web address, not something on this PC or the home network."""
    try:
        u = urlparse(url)
        host = (u.hostname or "").lower()
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or not host or host == "localhost" or host.endswith((".local", ".localhost", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host


def video_download(ctx: ToolContext, url: str, sound_only: bool = False) -> str:
    if not public_url(url):
        return "ERROR: give the full web address of the video's page, starting with https://"
    try:
        from yt_dlp import YoutubeDL
        from yt_dlp.utils import YoutubeDLError
    except ImportError:
        return "ERROR: yt-dlp isn't installed (pip install -r requirements.txt)."
    ctx.web_seen = True
    folder = ctx.workspace / "videos"
    folder.mkdir(parents=True, exist_ok=True)
    stopped = getattr(ctx, "stopped", None)

    def watch(_):
        if callable(stopped) and stopped():
            raise VideoError("Stopped by the user.")

    try:
        options = {
            "outtmpl": str(folder / "%(title).80B [%(id)s].%(ext)s"), "windowsfilenames": True, "noplaylist": True, "overwrites": False,
            "quiet": True, "no_warnings": True, "noprogress": True, "ffmpeg_location": str(Path(_find(ctx, "ffmpeg")).parent),
            "format": "ba[ext=m4a]/ba/b[height<=480]/b" if sound_only else "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b",
            "max_filesize": 4_000_000_000, "progress_hooks": [watch],
            # No cookies or logins are passed on, and copy-protected formats stay off: only what any visitor can watch.
            "usenetrc": False, "allow_unplayable_formats": False,
        }
        if sound_only:  # some sites only offer the whole video: keep just its sound
            options["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}]
        else:
            options["merge_output_format"] = "mp4"
        with YoutubeDL(options) as y:
            d = y.extract_info(url, download=True)
            if d and d.get("entries"):
                d = next((e for e in d["entries"] if e), None)
        files = [Path(x["filepath"]) for x in (d or {}).get("requested_downloads") or [] if x.get("filepath")]
        if not files or not files[0].is_file():
            return "ERROR: nothing was downloaded (it may be live, bigger than 4 GB, or not a video)."
        return _done(ctx, files[0], "Downloaded.")
    except VideoError as e:
        return f"ERROR: {e}"
    except YoutubeDLError as e:
        return "ERROR: couldn't download it: " + re.sub(r"\x1b\[[0-9;]*m", "", str(e)).removeprefix("ERROR: ")[:300]


def _describe(a: dict) -> str:
    names = [Path(str(x)).name for x in ([a["path"]] if a.get("path") else a.get("paths") or [])]
    return f"Video: {a['action']} {' + '.join(names)}".strip()


def register(reg: Registry) -> None:
    text = {"type": "string"}
    reg.add(Tool(
        "video",
        "Edit a video on this PC. Always makes a new file; the original stays. Actions: info (length, size); cut (keep start to end); "
        "remove (take start to end out); join (paths, in order); convert (format; mp3 = only the sound); shrink (size_mb to fit a limit); "
        "music (audio = music file, volume 0-1); subtitles (listens to the speech and writes it into the picture; burn=false for only a "
        ".srt file); reshape (shape vertical for phones, square, wide; fill blur or crop); speed (2 = twice as fast); frame (picture at start).",
        params(["action"], action={"type": "string", "enum": list(ACTIONS)}, path={**text, "description": "the video"},
               paths={"type": "array", "items": text}, start={**text, "description": "like 1:23"}, end=text, audio=text,
               volume={"type": "number"}, size_mb={"type": "number"}, format={"type": "string", "enum": list(FORMATS)},
               speed={"type": "number"}, shape={"type": "string", "enum": list(SHAPES)}, fill={"type": "string", "enum": ["blur", "crop"]},
               burn={"type": "boolean"}, language={**text, "description": "spoken language, like en or bg; leave out to detect"},
               output={**text, "description": "name for the new file, optional"}),
        video, describe=_describe))
    reg.add(Tool(
        "video_download",
        "Download a video from a web page into JARVIS's videos folder. Only for videos the user made, has permission for, or that are free "
        "to download. It can't get past logins, payments or copy protection.",
        params(["url"], url=text, sound_only={"type": "boolean"}), video_download, describe=lambda a: f"Download video from {a['url']}"))
