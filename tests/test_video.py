"""Video tool: time parsing, captions, safe addresses, and real FFmpeg runs on tiny made-up clips."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import ToolContext, build_registry
from jarvis.tools import video as V

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe")) or any((V.PROJECT_DIR / "tools" / "ffmpeg").glob("**/ffmpeg*"))
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="FFmpeg isn't installed here")


@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=DEFAULTS)


def _clip(ctx: ToolContext, name: str = "clip.mp4", seconds: float = 4, size: str = "320x240", sound: bool = True,
          crf: int = 23) -> Path:
    out = ctx.workspace / name
    args = [V._find(ctx, "ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=25:d={seconds}"]
    if sound:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:d={seconds}", "-c:a", "aac", "-shortest"]
    subprocess.run([*args, "-c:v", "libx264", "-crf", str(crf), "-pix_fmt", "yuv420p", str(out)], check=True)
    return out


def _tone(ctx: ToolContext, name: str = "song.mp3", seconds: float = 2) -> Path:
    out = ctx.workspace / name
    subprocess.run([V._find(ctx, "ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=660:d={seconds}", "-c:a", "libmp3lame", str(out)], check=True)
    return out


# ---- pure helpers ------------------------------------------------------------
def test_times_are_read_the_way_people_say_them():
    assert V.seconds("1:23") == 83 and V.seconds("00:01:23.5") == 83.5 and V.seconds(83) == 83 and V.seconds("83s") == 83
    assert V.seconds("1,5") == 1.5
    with pytest.raises(V.VideoError):
        V.seconds("a minute in")
    assert V.clock(83.5) == "1:23.5" and V.clock(3600) == "1:00:00" and V.clock(5) == "0:05"


def test_captions_split_on_pauses_and_sentences_and_read_long_enough():
    words = [(0.0, 0.3, " Hello"), (0.3, 0.6, " there."), (2.0, 2.2, " New"), (2.2, 2.4, " bit")]
    items = V.captions(words)
    assert [t for _, _, t in items] == ["Hello there.", "New bit"]
    assert items[0][1] >= 0.8 and items[0][1] <= 2.0  # at least 0.8 s, never over the next one
    long = [(i * 0.3, i * 0.3 + 0.3, f" word{i}") for i in range(30)]
    assert all(len(line) <= 42 for _, _, t in V.captions(long) for line in t.split("\n"))
    srt = V.srt_text([(1.5, 3.25, "Hi")])
    assert srt == "1\n00:00:01,500 --> 00:00:03,250\nHi\n"


def test_only_public_web_addresses_can_be_downloaded():
    assert V.public_url("https://commons.wikimedia.org/wiki/File:x.webm")
    for bad in ("file:///C:/x.mp4", "http://localhost:8765/", "http://192.168.1.5/a.mp4", "http://router.local/x",
                "https://10.0.0.1/v", "ftp://example.com/v.mp4", "not a url"):
        assert not V.public_url(bad), bad


def test_video_tools_are_registered_and_unknown_actions_explain_themselves(ctx):
    reg = build_registry(DEFAULTS)
    assert "video" in reg.tools and "video_download" in reg.tools
    assert V.video(ctx, "dance").startswith("ERROR: action is one of info, cut")
    assert V.video(ctx, "info").startswith("ERROR: Which video?")
    assert "ERROR" in V.video_download(ctx, "http://127.0.0.1/x.mp4")


def test_jarvis_own_folders_are_off_limits(ctx):
    inside = V.PROJECT_DIR / "README.md"
    assert V.video(ctx, "info", path=str(inside)) == "ERROR: JARVIS's own folders are off limits."


# ---- with FFmpeg -------------------------------------------------------------
@needs_ffmpeg
def test_info_cut_and_nothing_is_ever_overwritten(ctx):
    clip = _clip(ctx)
    info = V.video(ctx, "info", path=str(clip))
    assert "Length 0:04" in info and "320x240" in info and "sound: aac" in info
    first = V.video(ctx, "cut", path="clip", start="0:01", end="0:03")  # found by name, without the ending
    assert first.startswith("Kept 0:01 to 0:03.") and "clip-cut.mp4" in first and "(0:02" in first
    second = V.video(ctx, "cut", path=str(clip), start=1, end=2)
    assert "clip-cut-2.mp4" in second
    assert clip.stat().st_size > 0 and not list(ctx.workspace.glob(".*part*"))
    assert V.video(ctx, "cut", path=str(clip), start="0:09").startswith("ERROR: The video is only 0:04 long.")
    assert V.video(ctx, "cut", path=str(clip), start="0:03", end="0:01").startswith("ERROR: The end has to be later")


@needs_ffmpeg
def test_remove_join_speed_and_reshape(ctx):
    a, b = _clip(ctx, "a.mp4"), _clip(ctx, "b.mp4", seconds=2, size="640x360", sound=False)
    out = V.video(ctx, "remove", path=str(a), start=1, end=2)
    assert out.startswith("Took out 0:01 to 0:02.") and "(0:03" in out
    joined = V.video(ctx, "join", paths=[str(a), str(b)])
    assert joined.startswith("Joined 2 videos.") and "320x240" in joined and "(0:06" in joined
    assert V.video(ctx, "join", paths=[str(a)]).startswith("ERROR: Give at least two")
    fast = V.video(ctx, "speed", path=str(a), speed=2)
    assert "a-2x.mp4" in fast and "(0:02" in fast
    assert V.video(ctx, "speed", path=str(a), speed=1).startswith("ERROR")
    tall = V.video(ctx, "reshape", path=str(b), shape="vertical")
    assert "1080x1920" in tall and "blurred background" in tall
    square = V.video(ctx, "reshape", path=str(b), shape="square", fill="crop")
    assert "1080x1080" in square and "cut off" in square


@needs_ffmpeg
def test_convert_shrink_music_and_frame(ctx):
    clip = _clip(ctx, seconds=3)
    mp3 = V.video(ctx, "convert", path=str(clip), format="mp3")
    assert mp3.startswith("Converted to mp3.") and "clip-converted.mp3" in mp3
    gif = V.video(ctx, "convert", path=str(clip), format="gif")
    assert "clip-converted.gif" in gif
    mov = V.video(ctx, "convert", path=str(clip), format="mov")  # h264 + aac: only the container changes
    assert "clip-converted.mov" in mov
    big = _clip(ctx, "big.mp4", seconds=4, size="640x480", crf=8)
    assert big.stat().st_size > 80_000
    small = V.video(ctx, "shrink", path=str(big), size_mb=0.08)
    assert "to fit 0.08 MB" in small or "as small as I could" in small
    assert "can't fit" in V.video(ctx, "shrink", path=str(big), size_mb=0.001)
    already = V.video(ctx, "shrink", path=str(clip), size_mb=50)
    assert "already" in already
    song = _tone(ctx)
    mixed = V.video(ctx, "music", path=str(clip), audio=str(song), volume=30)
    assert "at 30% volume, under the original sound" in mixed and "(0:03" in mixed
    pic = V.video(ctx, "frame", path=str(clip), start="0:01")
    assert pic == f"Saved the picture at 0:01 as {ctx.workspace / 'clip-picture.png'}."


@needs_ffmpeg
def test_subtitles_are_saved_and_burned_in(ctx, monkeypatch):
    clip = _clip(ctx, seconds=3)
    heard = [(0.2, 0.6, " Hello"), (0.6, 1.0, " from"), (1.0, 1.5, " JARVIS.")]
    monkeypatch.setattr(V, "_hear", lambda c, wav, language: (heard, "en"))
    only_srt = V.video(ctx, "subtitles", path=str(clip), burn=False)
    assert only_srt.startswith("Saved subtitles") and "Language heard: en" in only_srt
    srt = (ctx.workspace / "clip-subtitles.srt").read_text(encoding="utf-8")
    assert "Hello from JARVIS." in srt and "00:00:00,200 -->" in srt
    burned = V.video(ctx, "subtitles", path=str(clip))
    assert burned.startswith("Put subtitles in the picture") and "clip-subtitled.mp4" in burned
    silent = _clip(ctx, "quiet.mp4", seconds=1, sound=False)
    assert "no sound" in V.video(ctx, "subtitles", path=str(silent))


@needs_ffmpeg
def test_stop_button_ends_a_long_job_and_leaves_nothing_half_done(ctx):
    clip = _clip(ctx, seconds=2)
    ctx.stopped = lambda: True
    assert V.video(ctx, "reshape", path=str(clip)) == "ERROR: Stopped by the user."
    assert not list(ctx.workspace.glob("*vertical*")) and not list(ctx.workspace.glob(".*part*"))


@needs_ffmpeg
def test_new_files_stay_in_the_users_folders(ctx, tmp_path):
    clip = _clip(ctx)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    out = V.video(ctx, "cut", path=str(clip), start=0, end=1, output=str(outside / "x.mp4"))
    assert out.startswith("ERROR: New files can only be saved in your own folders")
