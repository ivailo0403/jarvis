"""The media and file modules, each against a stand-in for its program: Upscayl, OBS, Pear Desktop, ebook2audiobook,
OpenSCAD, the sketch tool, rclone and Syncthing."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import stat
import struct
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import Risk, ToolContext, build_registry
from jarvis.tools import audiobooks, draw, music, obs, openscad, sketch, sync, upscayl

pytestmark = pytest.mark.skipif(os.name == "nt", reason="stand-in programs are shell scripts")


def make_ctx(tmp_path: Path, **cfg) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return ToolContext(workspace=ws, allowed_roots=[ws, tmp_path], data_dir=tmp_path / "data", cfg={**DEFAULTS, **cfg})


def script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


# ---- Upscayl ----
def test_upscale_runs_upscayl_bin_with_its_models(tmp_path):
    binp = script(tmp_path / "Upscayl" / "resources" / "bin" / "upscayl-bin", """
import sys
from PIL import Image
a = sys.argv
i, o, s = a[a.index('-i') + 1], a[a.index('-o') + 1], int(a[a.index('-s') + 1])
assert a[a.index('-n') + 1] == 'digital-art-4x'
img = Image.open(i); img.resize((img.width * s, img.height * s)).save(o)
""")
    (tmp_path / "Upscayl" / "resources" / "models").mkdir()
    for m in ("upscayl-standard-4x", "digital-art-4x", "my-own-2x"):
        (tmp_path / "Upscayl" / "resources" / "models" / f"{m}.param").write_text("x")
    ctx = make_ctx(tmp_path, programs={"upscayl": str(binp)})
    from PIL import Image

    Image.new("RGB", (40, 30), "red").save(ctx.workspace / "a.png")
    assert [m["id"] for m in upscayl.status(ctx)["models"]] == ["upscayl-standard-4x", "digital-art-4x", "my-own-2x"]
    out = upscayl.upscale(ctx, "a.png", scale=3, model="digital-art-4x")
    assert "now 120 x 90" in out and ctx.image
    assert "ERROR" in upscayl.upscale(ctx, "nope.png")


def test_upscale_without_upscayl(tmp_path):
    ctx = make_ctx(tmp_path, programs={"upscayl": str(tmp_path / "missing")})
    assert "isn't installed" in upscayl.upscale(ctx, "x.png")


# ---- edit_picture: img2img on stable-diffusion.cpp (recolour / restyle a photo) ----
def _sd_stub(tmp_path: Path) -> Path:
    # Stands in for sd-cli: checks it was driven as img2img with a real init image, then writes a PNG.
    return script(tmp_path / "sd" / "sd-cli", """
import sys
from PIL import Image
a = sys.argv
o = a[a.index('-o') + 1]
w, h = int(a[a.index('-W') + 1]), int(a[a.index('-H') + 1])
assert '-M' not in a                                  # this build has no img2img mode; -i alone triggers it
if '-i' in a:
    Image.open(a[a.index('-i') + 1]).load()           # the init image must be real and openable
    assert 0.0 < float(a[a.index('--strength') + 1]) <= 1.0
Image.new('RGB', (w, h), (0, 110, 0)).save(o)
""")


def _pics_ctx(tmp_path: Path):
    sd = _sd_stub(tmp_path)
    return make_ctx(tmp_path, pictures={"command": [str(sd)], "pause_brain": False, "timeout": 60})


def test_edit_picture_recolours_a_photo_from_a_file(tmp_path):
    from PIL import Image

    ctx = _pics_ctx(tmp_path)
    Image.new("RGB", (800, 600), "red").save(ctx.workspace / "room.png")
    out = draw.edit_picture(ctx, "a living room with a green cabinet", strength=0.5, source="room.png")
    assert "Changed the photo" in out and ctx.image
    assert ctx.image["width"] == 768 and ctx.image["height"] == 576  # kept the 4:3 shape, rounded to /64


def test_edit_picture_uses_the_photo_attached_in_chat(tmp_path):
    import io

    from PIL import Image

    ctx = _pics_ctx(tmp_path)
    buf = io.BytesIO()
    Image.new("RGB", (512, 512), "blue").save(buf, "JPEG")
    ctx.last_photo = {"media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode()}
    out = draw.edit_picture(ctx, "make it green")
    assert "Changed the photo" in out and ctx.image


def test_edit_picture_without_a_photo_asks_for_one(tmp_path):
    out = draw.edit_picture(_pics_ctx(tmp_path), "make it green")
    assert "no photo" in out.lower()


def test_edit_picture_needs_picture_making_set_up(tmp_path):
    assert "isn't set up" in draw.edit_picture(make_ctx(tmp_path), "x", source="a.png")


# ---- OBS: a stand-in obs-websocket 5 server ----
class FakeOBS:
    def __init__(self, password: str = "pw") -> None:
        self.password, self.calls, self.srv = password, [], socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self.loop, daemon=True).start()

    def send(self, c, obj):
        data = json.dumps(obj).encode()
        head = bytes([0x81]) + (bytes([len(data)]) if len(data) < 126 else bytes([126]) + struct.pack(">H", len(data)))
        c.sendall(head + data)

    def recv(self, c):
        b1, b2 = c.recv(2)
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", c.recv(2))[0]
        mask = c.recv(4)
        data = b""
        while len(data) < n:
            data += c.recv(n - len(data))
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        return None if b1 & 0x0F == 0x8 else json.loads(data)

    def loop(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self.client, args=(c,), daemon=True).start()

    def client(self, c):
        req = b""
        while b"\r\n\r\n" not in req:
            req += c.recv(1024)
        key = [ln.split(b": ")[1] for ln in req.split(b"\r\n") if ln.lower().startswith(b"sec-websocket-key")][0]
        acc = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()).decode()
        c.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {acc}\r\n\r\n".encode())
        self.send(c, {"op": 0, "d": {"rpcVersion": 1, "authentication": {"salt": "SALT", "challenge": "CH"}}})
        ident = self.recv(c)
        secret = base64.b64encode(hashlib.sha256((self.password + "SALT").encode()).digest()).decode()
        good = base64.b64encode(hashlib.sha256((secret + "CH").encode()).digest()).decode()
        if ident["d"].get("authentication") != good:
            c.sendall(bytes([0x88, 2]) + struct.pack(">H", 4009))
            c.close()
            return
        self.send(c, {"op": 2, "d": {"negotiatedRpcVersion": 1}})
        while True:
            try:
                m = self.recv(c)
            except (OSError, ValueError):
                return
            if m is None:
                return
            d = m["d"]
            self.calls.append((d["requestType"], d["requestData"]))
            data = {"GetSceneList": {"scenes": [{"sceneName": "Game"}, {"sceneName": "Camera"}]},
                    "GetCurrentProgramScene": {"sceneName": "Camera", "currentProgramSceneName": "Camera"},
                    "GetRecordStatus": {"outputActive": True, "outputPaused": False, "outputTimecode": "00:01:02.000"},
                    "GetStreamStatus": {"outputActive": False}, "GetInputList": {"inputs": [{"inputName": "Mic/Aux"}]},
                    "StopRecord": {"outputPath": "C:/Videos/rec.mkv"}}.get(d["requestType"], {})
            ok = d["requestType"] != "SetCurrentProgramScene" or d["requestData"]["sceneName"] in ("Game", "Camera")
            self.send(c, {"op": 7, "d": {"requestType": d["requestType"], "requestId": d["requestId"],
                                         "requestStatus": {"result": ok, "code": 100 if ok else 600}, "responseData": data}})


def test_obs_logs_in_and_drives_recording_and_scenes(tmp_path):
    fake = FakeOBS("s3cret")
    ctx = make_ctx(tmp_path, obs={"port": fake.port, "password": "s3cret"})
    assert "Recording: ON 00:01:02" in obs.obs(ctx, "status")
    assert "'Game'" in obs.obs(ctx, "scene", "game")
    assert "Saved: C:/Videos/rec.mkv" in obs.obs(ctx, "record_stop")
    assert "Muted 'Mic/Aux'" in obs.obs(ctx, "mute", "mic")
    assert "ERROR" in obs.obs(ctx, "scene", "nope")
    st = obs.status(ctx)
    assert st["connected"] and st["scenes"] == ["Camera", "Game"] and st["scene"] == "Camera"
    bad = make_ctx(tmp_path, obs={"port": fake.port, "password": "wrong"})
    assert "refused the password" in obs.obs(bad, "status")


def test_obs_going_live_asks_unless_he_said_stream(tmp_path):
    ctx = make_ctx(tmp_path)
    t = build_registry({}).tools["obs"]
    ctx.request = "start recording"
    assert t.risk_for({"action": "stream_start"}, ctx) == Risk.CONFIRM
    assert t.risk_for({"action": "record_start"}, ctx) == Risk.SAFE
    ctx.request = "go live on twitch"
    assert t.risk_for({"action": "stream_start"}, ctx) == Risk.SAFE


def test_obs_not_running(tmp_path):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert "OBS isn't answering" in obs.obs(make_ctx(tmp_path, obs={"port": port, "password": ""}), "status")


# ---- Pear Desktop ----
def test_music_controls_and_search(tmp_path):
    calls = []
    state = {"auth": False}

    def handler(req: httpx.Request):
        calls.append((req.method, req.url.path, req.content.decode() or ""))
        if req.url.path == "/auth/jarvis":
            state["auth"] = True
            return httpx.Response(200, json={"accessToken": "tok"})
        if req.headers.get("authorization") != "Bearer tok":
            return httpx.Response(401)
        p = req.url.path
        if p == "/api/v1/song":
            return httpx.Response(200, json={"title": "Song A", "artist": "Band", "isPaused": False, "songDuration": 200, "elapsedSeconds": 65})
        if p == "/api/v1/search":
            item = {"musicResponsiveListItemRenderer": {"flexColumns": [
                {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Thunder"}]}}},
                {"musicResponsiveListItemFlexColumnRenderer": {"text": {"runs": [{"text": "Imagine Dragons"}]}}}],
                "playlistItemData": {"videoId": "abc123"}}}
            return httpx.Response(200, json={"contents": {"x": [item]}})
        if p == "/api/v1/volume" and req.method == "GET":
            return httpx.Response(200, json={"state": 40, "isMuted": False})
        return httpx.Response(204)

    ctx = make_ctx(tmp_path)
    tr = httpx.MockTransport(handler)
    assert "'Song A' by Band, 1:05 of 3:20 — playing" in music.music(ctx, "now", transport=tr)
    assert state["auth"] and (ctx.data_dir / "connections" / "pear.key").read_text() == "tok"
    assert "Playing 'Thunder' – Imagine Dragons" in music.music(ctx, "play_song", query="thunder", transport=tr)
    assert ("POST", "/api/v1/queue", json.dumps({"videoId": "abc123", "insertPosition": "INSERT_AFTER_CURRENT_VIDEO"})) in \
        [(m, p, json.dumps(json.loads(b)) if b else b) for m, p, b in calls]
    assert "Volume set to 70%" in music.music(ctx, "volume", value=70, transport=tr)
    assert "Volume 40%" in music.music(ctx, "volume", transport=tr)


def test_music_when_pear_is_closed(tmp_path):
    def handler(req):
        raise httpx.ConnectError("refused")

    out = music.music(make_ctx(tmp_path), "next", transport=httpx.MockTransport(handler))
    assert "isn't answering" in out


# ---- ebook2audiobook ----
def test_audiobook_runs_in_the_background_and_reports(tmp_path):
    tool = tmp_path / "e2a"
    (tool / "app.py").parent.mkdir()
    (tool / "app.py").write_text("")
    script(tool / "ebook2audiobook.command", """
import sys, time, pathlib
a = sys.argv
out = pathlib.Path(a[a.index('--output_dir') + 1])
assert '--headless' in a and a[a.index('--language') + 1] == 'bul'
print('Converting 50%', flush=True)
time.sleep(0.3)
(out / 'book.m4b').write_bytes(b'x')
print('done 100%', flush=True)
""")
    ctx = make_ctx(tmp_path, programs={"ebook2audiobook": str(tool)}, audiobooks={"folder": str(tmp_path / "Audiobooks")})
    (ctx.workspace / "Book One.epub").write_bytes(b"PK")
    out = audiobooks.audiobook(ctx, "make", "Book One.epub", language="bg")
    assert "Started making the audiobook" in out
    for _ in range(50):
        if (tmp_path / "Audiobooks" / "Book One" / "book.m4b").exists():
            break
        time.sleep(0.1)
    time.sleep(0.3)
    st = audiobooks.status(ctx)
    assert st["books"][0]["name"] == "book.m4b" and "100%" in st["jobs"][0]["progress"]
    assert "finished" in audiobooks.audiobook(ctx, "status")
    assert "ERROR" in audiobooks.audiobook(ctx, "make", "notes.xyz")


# ---- OpenSCAD ----
def test_openscad_exports_and_measures(tmp_path):
    binp = script(tmp_path / "openscad", """
import sys, struct
a = sys.argv
o = a[a.index('-o') + 1]
if o.endswith('.png'):
    from PIL import Image; Image.new('RGB', (64, 48), 'white').save(o)
else:
    tri = struct.pack('<12fH', 0,0,1, 0,0,0, 40,0,0, 40,30,15, 0)
    open(o, 'wb').write(b' ' * 80 + struct.pack('<I', 1) + tri)
""")
    ctx = make_ctx(tmp_path, programs={"openscad": str(binp)})
    out = openscad.openscad_run(ctx, openscad.EXAMPLE, "box")
    assert "Size 40.0 x 30.0 x 15.0 mm" in out and ctx.image
    t = build_registry({}).tools["openscad_run"]
    assert t.risk_for({"script": 'import("C:/x.stl");'}, ctx) == Risk.CONFIRM
    assert t.risk_for({"script": "cube(10);"}, ctx) == Risk.SAFE


# ---- sketches ----
def test_sketch_makes_an_excalidraw_file(tmp_path):
    ctx = make_ctx(tmp_path)
    out = sketch.sketch(ctx, [{"type": "box", "x": 5, "y": 5, "w": 25, "h": 12, "text": "Склад", "fill": "blue"},
                              {"type": "arrow", "x": 30, "y": 11, "x2": 45, "y2": 11, "color": "red"},
                              {"type": "circle", "x": 50, "y": 5, "w": 10}, {"type": "text", "x": 5, "y": 40, "text": "Hi"}],
                        title="Shop")
    assert ".excalidraw" in out and ctx.image
    f = next((ctx.workspace / "sketches").glob("*.excalidraw"))
    els = json.loads(f.read_text(encoding="utf-8"))["elements"]
    assert {"rectangle", "line", "ellipse", "text"} <= {e["type"] for e in els}
    assert any(e.get("text") == "Склад" for e in els)
    assert sketch.status(ctx)["files"][0]["png"]
    assert "ERROR" in sketch.sketch(ctx, [])


# ---- rclone ----
def test_cloud_lists_copies_and_mirroring_asks(tmp_path):
    binp = script(tmp_path / "rclone", """
import sys, json
a = sys.argv[1:]
if a[0] == 'listremotes':
    print('2026/12/17 22:00:00 NOTICE: Config file "C:/x/rclone.conf" not found - using defaults', file=sys.stderr)
    print('gdrive:  drive')
elif a[0] == 'lsjson': print(json.dumps([{"Name": "Photos", "IsDir": True}, {"Name": "a.txt", "Size": 2000000}]))
elif a[0] in ('copy', 'sync'): print('INFO  : a.txt: Copied (new)'); print('INFO  : b.txt: Copied (new)')
elif a[0] == 'about': print(json.dumps({"total": 15e9, "used": 5e9, "free": 10e9}))
""")
    ctx = make_ctx(tmp_path, programs={"rclone": str(binp)})
    assert sync.cloud(ctx, "remotes") == "Connected clouds:\ngdrive:  drive"
    assert sync.status(ctx)["remotes"] == ["gdrive:  drive"]
    assert sync.remotes(str(script(tmp_path / "rc2", "import sys\nprint('2026/12/17 NOTICE: Config file not found - using defaults')"))) == []
    lst = sync.cloud(ctx, "list", "gdrive:")
    assert "[folder] Photos" in lst and "a.txt (2.0 MB)" in lst
    assert "2 file(s) copied" in sync.cloud(ctx, "copy", "gdrive:Photos", "photos")
    assert "free 10.00 GB" in sync.cloud(ctx, "about", "gdrive:")
    t = build_registry({}).tools["cloud"]
    assert t.risk_for({"action": "sync"}, ctx) == Risk.CONFIRM and t.risk_for({"action": "copy"}, ctx) == Risk.SAFE


# ---- Syncthing ----
def test_syncthing_status_rescan_pause(tmp_path):
    seen = []

    def handler(req: httpx.Request):
        assert req.headers["X-API-Key"] == "KEY"
        seen.append((req.method, req.url.path, dict(req.url.params), req.content.decode()))
        p = req.url.path
        if p == "/rest/config/folders":
            return httpx.Response(200, json=[{"id": "abcd-1", "label": "Photos", "path": "C:/Photos", "paused": False}])
        if p == "/rest/config/devices":
            return httpx.Response(200, json=[{"deviceID": "ME-1111", "name": "pc"}, {"deviceID": "PHONE-22", "name": "Phone"}])
        if p == "/rest/system/connections":
            return httpx.Response(200, json={"connections": {"PHONE-22": {"connected": True}}})
        if p == "/rest/system/status":
            return httpx.Response(200, json={"myID": "ME-1111"})
        if p == "/rest/db/status":
            return httpx.Response(200, json={"state": "idle", "needFiles": 3, "localFiles": 10, "localBytes": 100, "errors": 0})
        return httpx.Response(200, json={})

    ctx = make_ctx(tmp_path, syncthing={"key": "KEY", "url": "http://127.0.0.1:8384"})
    tr = httpx.MockTransport(handler)
    out = sync.syncthing(ctx, "status", transport=tr)
    assert "Photos: idle, 3 file(s) to sync" in out and "Phone: connected" in out and "pc:" not in out
    assert "rescanning 'Photos'" in sync.syncthing(ctx, "rescan", "photos", transport=tr)
    assert ("POST", "/rest/db/scan", {"folder": "abcd-1"}, "") in seen
    assert "Paused" in sync.syncthing(ctx, "pause", "Photos", transport=tr)
    assert ("PATCH", "/rest/config/folders/abcd-1") in [(m, p) for m, p, *_ in seen]
    assert "ERROR" in sync.syncthing(ctx, "pause", "Music", transport=tr)


def test_syncthing_key_from_its_config_file(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".config" / "syncthing").mkdir(parents=True)
    (home / ".config" / "syncthing" / "config.xml").write_text(
        "<configuration><gui><address>127.0.0.1:8385</address><apikey>ABC</apikey></gui></configuration>")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "nowhere"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "nowhere"))
    assert sync.st_settings({}) == ("http://127.0.0.1:8385", "ABC")


# ---- the dashboard screens ----
def test_every_screen_answers(tmp_path):
    from jarvis.dashboard.core import Core
    from jarvis.dashboard.server import Dashboard
    from tests.test_dashboard import parts, serve

    agent, power, brain, ws = parts(tmp_path)
    core = Core(agent, DEFAULTS, confirm_timeout=5)
    d = serve(Dashboard(core, power, voice=None, port=0), brain, ws)
    try:
        from jarvis.tools import SCREEN_MODULES

        for name in SCREEN_MODULES:
            r = d.client.get(f"/api/x/{name}")
            assert r.status_code == 200, (name, r.text)
        assert d.client.get("/api/x/../secrets").status_code == 404
        assert d.client.get("/api/x/guard").status_code == 404
        tools = {t["name"]: t["group"] for t in d.client.get("/api/apps").json()["tools"]}
        assert tools.get("workshop") == "Workshop" and tools.get("obs") == "Media" and tools.get("cloud") == "Sync"
    finally:
        d.client.close()
        d.stop()
        core.close()


# ---- Motion (HyperFrames) ----
def test_motion_renders_a_title_card_with_the_hyperframes_cli(tmp_path):
    from jarvis.tools import motion

    # stand-ins for node, ffmpeg, and the hyperframes CLI (the last writes the -o file)
    node_p = script(tmp_path / "nodejs" / "node", "print('v22.19.0')")
    ff = script(tmp_path / "ff" / "bin" / "ffmpeg", "print('ffmpeg')")
    # The fake CLI enforces what the real HyperFrames runtime needs, so a regression fails the test:
    # a root data-duration, and a timeline registered synchronously (not inside DOMContentLoaded, which
    # the runtime probes before it would fire -> "zero duration" failure).
    hf = script(tmp_path / "hf" / "hyperframes", """
import re, sys
a = sys.argv
comp = a[a.index('-c') + 1]; out = a[a.index('-o') + 1]
assert a[a.index('--fps') + 1] == '24'
page = open(comp, encoding='utf-8').read()
assert 'data-composition-id' in page
assert re.search(r'data-composition-id[^>]*data-duration="\\d', page), 'root div needs data-duration'
assert 'DOMContentLoaded' not in page, 'timeline must be built synchronously'
assert '__timelines' in page
open(out, 'wb').write(b'\\x00\\x00\\x00\\x18ftypmp42' + b'0' * 4000)
""")
    ctx = make_ctx(tmp_path, programs={"node": str(node_p), "ffmpeg": str(ff), "hyperframes": str(hf)})
    st = motion.status(ctx)
    assert st["installed"] and st["node"] and st["ffmpeg"] and st["hyperframes"]
    out = motion.motion_make(ctx, text="Hameleon", subtitle="your home", seconds=4, width=1080, height=1080, fps=24,
                             name="intro")
    assert "Made" in out and "1080x1080" in out
    made = list((ctx.workspace / "motion").glob("*.mp4"))
    assert made and made[0].stat().st_size > 1000
    html = (ctx.workspace / "motion").glob("*.html").__next__().read_text(encoding="utf-8")
    assert "Hameleon" in html and "__timelines" in html
    assert 'data-duration=' in html and "DOMContentLoaded" not in html


def test_motion_injects_a_duration_into_a_composition_that_forgot_one(tmp_path, monkeypatch):
    from jarvis.tools import motion

    monkeypatch.setattr(motion, "node", lambda cfg: "node")
    monkeypatch.setattr(motion, "ffmpeg", lambda cfg: "ffmpeg")
    monkeypatch.setattr(motion, "runner", lambda cfg: ["hyperframes"])
    captured = {}
    monkeypatch.setattr(motion.progs, "run",
                        lambda argv, **k: captured.update(page=Path(argv[argv.index("-c") + 1]).read_text(encoding="utf-8")) or (1, ""))
    ctx = make_ctx(tmp_path)
    bare = '<!doctype html><html><body><div id="main" data-composition-id="main" data-width="1280" data-height="720"><h1>x</h1></div></body></html>'
    motion.motion_make(ctx, html=bare, seconds=7)
    assert 'data-duration="7.00"' in captured["page"]
    # a composition that already sets its own duration is left alone
    captured.clear()
    good = bare.replace('data-height="720"', 'data-height="720" data-duration="3"')
    motion.motion_make(ctx, html=good, seconds=7)
    assert 'data-duration="3"' in captured["page"] and 'data-duration="7' not in captured["page"]


def test_motion_says_what_is_missing_when_a_program_is_absent(tmp_path, monkeypatch):
    from jarvis.tools import motion

    ctx = make_ctx(tmp_path)
    monkeypatch.setattr(motion, "node", lambda cfg: None)
    assert "Node.js isn\'t installed" in motion.motion_make(ctx, text="hi")
    monkeypatch.setattr(motion, "node", lambda cfg: "node")
    monkeypatch.setattr(motion, "runner", lambda cfg: None)
    assert "HyperFrames isn\'t installed" in motion.motion_make(ctx, text="hi")
    monkeypatch.setattr(motion, "runner", lambda cfg: ["hyperframes"])
    monkeypatch.setattr(motion, "ffmpeg", lambda cfg: None)
    assert "FFmpeg isn\'t installed" in motion.motion_make(ctx, text="hi")


def test_motion_needs_either_text_or_html(tmp_path, monkeypatch):
    from jarvis.tools import motion

    monkeypatch.setattr(motion, "node", lambda cfg: "node")
    monkeypatch.setattr(motion, "ffmpeg", lambda cfg: "ffmpeg")
    monkeypatch.setattr(motion, "runner", lambda cfg: ["hyperframes"])
    ctx = make_ctx(tmp_path)
    assert "give me either" in motion.motion_make(ctx, text="", html="  ")


def test_motion_asks_first_when_a_composition_reaches_outside_the_cdn(tmp_path):
    from jarvis.tools import motion

    reg = build_registry({**DEFAULTS, "tools": {"disabled": []}})
    tool = reg.get("motion_make")
    ctx = make_ctx(tmp_path)
    safe = '<div data-composition-id="main"><script src="https://cdnjs.cloudflare.com/x/gsap.js"></script></div>'
    risky = '<div><script src="https://evil.example/x.js"></script></div>'
    assert tool.risk_for({"html": safe}, ctx) == Risk.SAFE
    assert tool.risk_for({"html": risky}, ctx) == Risk.CONFIRM
    assert tool.risk_for({"html": '<img src="file:///c:/secrets">'}, ctx) == Risk.CONFIRM


def test_motion_render_argv_is_well_formed():
    from jarvis.tools import motion

    argv = motion.render_argv(["npx", "-y", "hyperframes"], Path("/w/comp.html"), Path("/w/out.mp4"), fps=60)
    assert argv[:4] == ["npx", "-y", "hyperframes", "render"]
    assert "-c" in argv and "-o" in argv and argv[argv.index("--fps") + 1] == "60"


def test_defense_screen_can_force_a_fresh_read(tmp_path):
    from jarvis.dashboard.core import Core
    from jarvis.dashboard.server import Dashboard
    from tests.test_dashboard import parts, serve

    agent, power, brain, ws = parts(tmp_path)
    core = Core(agent, DEFAULTS, confirm_timeout=5)
    d = serve(Dashboard(core, power, voice=None, port=0), brain, ws)
    try:
        # ?fresh=1 is accepted (defense.status takes a fresh flag); other screens ignore the query.
        assert d.client.get("/api/x/defense", params={"fresh": "1"}).status_code == 200
        assert d.client.get("/api/x/defense").status_code == 200
    finally:
        d.client.close()
        d.stop()
        core.close()
