"""Video tool tests. The ones that edit use small clips FFmpeg makes itself, and are skipped without FFmpeg."""

from __future__ import annotations

import subprocess

import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import ToolContext
from jarvis.tools import video as V
from jarvis.tools.registry import Registry


@pytest.fixture
def ctx(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "data").mkdir()
    return ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=DEFAULTS)


def clip(ctx, name, secs=3, size="320x240", sound=True, where=None, rate=25):
    """A moving test picture with a tone."""
    try:
        exe = V._find(ctx, "ffmpeg")
    except V.VideoError:
        pytest.skip("FFmpeg isn't installed")
    out = (where or ctx.workspace) / name
    tone = ["-f", "lavfi", "-i", f"sine=440:d={secs}", "-c:a", "aac"] if sound else []
    subprocess.run([exe, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={size}:r={rate}:d={secs}", *tone, "-pix_fmt", "yuv420p", str(out)], check=True)
    return out


def made(ctx, name):
    return V.probe(ctx, ctx.workspace / name)


# ---------------- no FFmpeg needed ----------------
@pytest.mark.parametrize("text,want", [("1:23", 83), ("00:01:23.5", 83.5), ("83", 83), (83, 83), ("12.5s", 12.5), ("1:02:03", 3723), ("0,5", 0.5)])
def test_times_are_read(text, want):
    assert V.seconds(text) == want


@pytest.mark.parametrize("text", ["", "soon", "1:2:3:4", "-5", "1:-3"])
def test_bad_times_are_explained(text):
    with pytest.raises(V.VideoError):
        V.seconds(text)


def test_clock():
    assert [V.clock(x) for x in (0, 5, 83.5, 59.96, 3723)] == ["0:00", "0:05", "1:23.5", "1:00", "1:02:03"]


def test_captions_follow_speech():
    words = [(0.0, 0.4, " Good"), (0.4, 0.9, " evening,"), (0.9, 1.3, " sir."), (3.0, 3.3, " Your"), (3.3, 3.8, " inbox"), (3.8, 4.4, " is"), (4.4, 5, " clear.")]
    items = V.captions(words)
    assert [t for _, _, t in items] == ["Good evening, sir.", "Your inbox is clear."]  # the pause starts a new one
    assert items[0][0] == 0.0 and items[1][0] == 3.0
    text = V.srt_text(items)
    assert text.startswith("1\n00:00:00,000 --> 00:00:01,300\nGood evening, sir.\n\n2\n00:00:03,000 --> ")


def test_long_captions_are_split_and_never_overlap():
    words = [(i * 0.3, i * 0.3 + 0.3, f" word{i}") for i in range(60)]
    items = V.captions(words)
    assert len(items) > 2 and all(len(line) <= 60 for _, _, t in items for line in t.split("\n")) and all(t.count("\n") <= 1 for _, _, t in items)
    assert all(a[1] <= b[0] for a, b in zip(items, items[1:]))
    assert " ".join(t.replace("\n", " ") for _, _, t in items).split() == [f"word{i}" for i in range(60)]


def test_no_word_is_left_alone():
    text = " Good evening sir, your inbox is clear and tomorrow brings 12 degrees with light rain until noon."
    words = [(i * 0.3, i * 0.3 + 0.3, " " + w) for i, w in enumerate(text.split())]
    items = V.captions(words)
    assert len(items) == 2 and min(len(t.split()) for _, _, t in items) >= 3, items


def test_messages_for_wrong_files(ctx):
    (ctx.workspace / "a.txt").write_text("x")
    (ctx.data_dir / "x.mp4").write_text("x")
    assert "There is no file" in V.video(ctx, "info", path="nope.mp4")
    assert "isn't a" in V.video(ctx, "info", path="a.txt")
    assert "off limits" in V.video(ctx, "info", path=str(ctx.data_dir / "x.mp4"))
    assert "Which video" in V.video(ctx, "cut")
    assert "at least two" in V.video(ctx, "join", paths=[])
    assert V.video(ctx, "explode", path="a.mp4").startswith("ERROR")


def test_files_are_found_by_name(ctx, tmp_path):
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    ctx.allowed_roots.append(desktop)
    for f in (ctx.workspace / "Dog Training.mp4", ctx.workspace / "dog training.txt", desktop / "party.mov"):
        f.write_text("x")
    assert V._source(ctx, "dog training", V.VIDEO).name == "Dog Training.mp4"
    assert V._source(ctx, "party", V.VIDEO) == desktop / "party.mov"
    assert V._source(ctx, "nowhere/party.mov", V.VIDEO) == desktop / "party.mov"
    (desktop / "party.mp4").write_text("x")
    with pytest.raises(V.VideoError, match="Which one"):
        V._source(ctx, "party", V.VIDEO)


def test_new_files_stay_in_your_folders_and_replace_nothing(ctx, tmp_path):
    src = ctx.workspace / "a.mp4"
    (ctx.workspace / "a-cut.mp4").write_text("mine")
    assert V._target(ctx, src, None, "cut", ".mp4").name == "a-cut-2.mp4"
    assert V._target(ctx, src, "party.mov", "cut", ".mp4") == ctx.workspace / "party.mp4"
    assert V._target(ctx, src, "v1.2 final", "cut", ".mp4").name == "v1.2 final.mp4"
    assert V._target(ctx, tmp_path / "elsewhere" / "b.mp4", None, "cut", ".mp4") == ctx.workspace / "videos" / "b-cut.mp4"
    for bad in (str(tmp_path / "out.mp4"), "../out.mp4"):
        with pytest.raises(V.VideoError):
            V._target(ctx, src, bad, "cut", ".mp4")


@pytest.mark.parametrize("url,ok", [("https://example.com/v", True), ("http://127.0.0.1:8765/", False), ("http://localhost/x", False), ("http://192.168.1.1/", False),
                                    ("file:///C:/x.mp4", False), ("http://[::1]/", False), ("http://router/", False), ("ytsearch:cats", False), ("", False)])
def test_only_public_addresses_are_downloaded(url, ok):
    assert V.public_url(url) is ok


def test_tools_register():
    reg = Registry()
    V.register(reg)
    assert set(reg.tools) == {"video", "video_download"} and set(V.DO) == set(V.ACTIONS)
    assert reg.get("video").summary({"action": "join", "paths": ["C:/x/a.mp4", "b.mp4"]}) == "Video: join a.mp4 + b.mp4"


# ---------------- with FFmpeg ----------------
def test_info_and_cut_keep_the_original(ctx):
    src = clip(ctx, "a.mp4", 4)
    before = src.read_bytes()
    assert "0:04" in V.video(ctx, "info", path="a.mp4")
    out = V.video(ctx, "cut", path="a.mp4", start="0:01", end="0:03")
    assert "Saved" in out, out
    i = made(ctx, "a-cut.mp4")
    assert abs(i["seconds"] - 2) < 0.15 and i["audio"] and src.read_bytes() == before
    assert "only 0:04" in V.video(ctx, "cut", path="a.mp4", start="9:00")
    assert "later" in V.video(ctx, "cut", path="a.mp4", start="3", end="2")
    assert not list(ctx.workspace.glob(".*"))


def test_remove_a_piece(ctx):
    clip(ctx, "a.mp4", 5)
    V.video(ctx, "remove", path="a.mp4", start="1", end="3")
    assert abs(made(ctx, "a-shorter.mp4")["seconds"] - 3) < 0.2
    assert "whole video" in V.video(ctx, "remove", path="a.mp4", start="0", end="5")


def test_join_different_shapes_and_a_silent_one(ctx):
    clip(ctx, "a.mp4", 2, "320x240")
    clip(ctx, "b.mp4", 3, "240x426", sound=False, rate=30)
    out = V.video(ctx, "join", paths=["a.mp4", "b.mp4"], output="both")
    i = made(ctx, "both.mp4")
    assert "Joined 2" in out and abs(i["seconds"] - 5) < 0.25 and (i["width"], i["height"]) == (320, 240) and i["audio"]


@pytest.mark.parametrize("to,codec", [("mkv", "h264"), ("webm", "vp9"), ("gif", "gif"), ("mp3", None), ("wav", None)])
def test_convert(ctx, to, codec):
    clip(ctx, "a.mp4", 2)
    out = V.video(ctx, "convert", path="a.mp4", format=to)
    assert "Saved" in out, out
    i = made(ctx, f"a-converted.{to}")
    assert i["video"] == codec and abs(i["seconds"] - 2) < 0.2


def test_shrink_fits_the_limit(ctx):
    src = clip(ctx, "a.mp4", 12, "1280x720")
    limit = round(src.stat().st_size / 1e6 / 3, 2)
    out = V.video(ctx, "shrink", path="a.mp4", size_mb=limit)
    assert "to fit" in out, out
    assert (ctx.workspace / "a-small.mp4").stat().st_size <= limit * 1e6
    assert "nothing to do" in V.video(ctx, "shrink", path="a.mp4", size_mb=500)
    assert "can't fit" in V.video(ctx, "shrink", path="a.mp4", size_mb=0.01)


def test_short_music_is_repeated_to_the_end(ctx):
    clip(ctx, "a.mp4", 5)
    clip(ctx, "quiet.mp4", 5, sound=False)
    clip(ctx, "song.mp4", 2)
    V.video(ctx, "convert", path="song.mp4", format="mp3", output="song")
    for name in ("a.mp4", "quiet.mp4"):
        out = V.video(ctx, "music", path=name, audio="song.mp3", volume=30)
        assert "30% volume" in out, out
        i = made(ctx, name.replace(".mp4", "-music.mp4"))
        assert i["audio"] and abs(i["seconds"] - 5) < 0.2


def test_reshape_speed_and_frame(ctx):
    clip(ctx, "a.mp4", 2, "322x242")
    for fill in ("blur", "crop"):
        out = V.video(ctx, "reshape", path="a.mp4", shape="vertical", fill=fill, output=fill)
        i = made(ctx, f"{fill}.mp4")
        assert (i["width"], i["height"]) == (1080, 1920), out
    V.video(ctx, "speed", path="a.mp4", speed=2)
    V.video(ctx, "speed", path="a.mp4", speed=0.25)
    assert abs(made(ctx, "a-2x.mp4")["seconds"] - 1) < 0.2 and abs(made(ctx, "a-0.25x.mp4")["seconds"] - 8) < 0.4
    assert "speed goes" in V.video(ctx, "speed", path="a.mp4", speed=100)
    assert "Saved the picture" in V.video(ctx, "frame", path="a.mp4", start="0:01")
    assert (ctx.workspace / "a-picture.png").read_bytes().startswith(b"\x89PNG")


def test_subtitles_in_the_picture_or_only_a_file(ctx, monkeypatch):
    clip(ctx, "Мой клип's.mp4", 3)
    monkeypatch.setattr(V, "_hear", lambda c, wav, lang: ([(0.2, 0.8, " Добър"), (0.8, 1.4, " вечер,"), (1.4, 2, " сър.")], lang or "bg"))
    out = V.video(ctx, "subtitles", path="Мой клип's.mp4")
    assert "Put subtitles" in out and "bg" in out, out
    assert "Добър вечер, сър." in (ctx.workspace / "Мой клип's-subtitles.srt").read_text(encoding="utf-8")
    assert made(ctx, "Мой клип's-subtitled.mp4")["video"] == "h264"
    out = V.video(ctx, "subtitles", path="Мой клип's.mp4", burn=False, output="only")
    assert "Saved subtitles" in out and (ctx.workspace / "only.srt").exists() and not (ctx.workspace / "only.mp4").exists()
    clip(ctx, "silent.mp4", 1, sound=False)
    assert "no sound" in V.video(ctx, "subtitles", path="silent.mp4")


def test_stop_ends_the_job_and_leaves_nothing(ctx):
    clip(ctx, "a.mp4", 20, "1280x720")
    ctx.stopped = lambda: True
    assert "Stopped by the user" in V.video(ctx, "reshape", path="a.mp4")
    assert [p.name for p in ctx.workspace.iterdir()] == ["a.mp4"]


def test_a_broken_file_gives_a_plain_answer(ctx):
    clip(ctx, "a.mp4", 1)
    (ctx.workspace / "bad.mp4").write_bytes(b"not a video")
    assert "isn't a video" in V.video(ctx, "info", path="bad.mp4")
