"""The dashboard's Apps view: programs, folders, files and every tool by hand, through the same safety guard."""

from __future__ import annotations

import io
import json
import re
import threading
import time

import httpx
import pytest

from jarvis.config import DEFAULTS
from jarvis.dashboard import apps
from jarvis.dashboard.core import Core
from jarvis.dashboard.server import Dashboard
from jarvis.tools.registry import Risk, Tool, params
from tests.test_dashboard import parts, serve, wait_for


@pytest.fixture
def dash(tmp_path):
    agent, power, brain, ws = parts(tmp_path)
    opened: list[str] = []
    agent.registry.add(Tool("open_app", "Open an app.", params(["name"], name={"type": "string"}),
                            lambda ctx, name: opened.append(name) or f"Opened {name}."))
    agent.registry.add(Tool("echo_request", "Say what the user asked.", params(["text"], text={"type": "string"}),
                            lambda ctx, text: f"request={ctx.request}"))
    gate = threading.Event()
    agent.registry.add(Tool("slow", "Wait for the gate.", params([]), lambda ctx: "slept" if gate.wait(5) else "late"))
    core = Core(agent, DEFAULTS, confirm_timeout=5)
    d = serve(Dashboard(core, power, voice=None, port=0), brain, ws)
    d.tmp, d.opened, d.gate, d.core = tmp_path, opened, gate, core
    yield d
    gate.set()
    d.client.close()
    d.stop()
    core.close()


def finished(d, jid, seconds=8.0):
    def done():
        for j in d.client.get("/api/jobs").json()["jobs"]:
            if j["id"] == jid and j["state"] not in ("queued", "running"):
                return j
        return None
    return wait_for(done, seconds)


# ---------------- what the page lists ----------------
def test_the_catalog_lists_tools_programs_and_folders(dash, monkeypatch):
    assert dash.client.get("/api/apps", headers={"X-JARVIS-Token": "wrong"}).status_code == 401
    cat = dash.client.get("/api/apps").json()
    tools = {t["name"]: t for t in cat["tools"]}
    assert "jot" in tools and "read_file" in tools and "open_with" in tools and "open_web" in tools
    assert tools["launch"]["asks"] and not tools["jot"]["asks"]
    assert tools["jot"]["parameters"]["required"] == ["text"]
    groups = [t["group"] for t in cat["tools"]]
    assert groups.index("Files") < groups.index("Other")  # JARVIS's own groups first, in order
    assert {f["id"] for f in cat["folders"]} >= {"workspace", "pictures", "videos", "3d", "offers"}
    assert cat["examples"]["blender"] and "cut" in cat["video"]["actions"]


def test_plug_ins_join_their_group():
    assert apps.group_of("concat__clip_trim") == "Video"
    assert apps.group_of("desktop__Click") == "Screen and keyboard"
    assert apps.group_of("files__read") == "Plug-in: files"
    assert apps.group_of("make_picture") == "Pictures and 3D"


def test_programs_offered_are_only_the_installed_ones(monkeypatch):
    monkeypatch.setattr(apps, "start_menu", lambda fresh=False: [])
    cfg = {**DEFAULTS, "apps": {"aliases": {"mygame": "C:/Games/game.exe"}}}
    found = apps.programs(cfg, check=lambda target: target in ("notepad.exe", "C:/Games/game.exe"))
    ids = {p["id"] for p in found}
    assert "notepad" in ids and "alias:mygame" in ids and "word" not in ids


def test_the_start_menu_is_offered_whole(monkeypatch):
    monkeypatch.setattr(apps, "start_menu", lambda fresh=False: [
        {"id": "start:Microsoft.WindowsCalculator_8wekyb3d8bbwe!App", "name": "Calculator", "group": "Start menu",
         "target": "shell:AppsFolder\\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"}])
    found = apps.programs(DEFAULTS, check=lambda t: False)
    assert [p["name"] for p in found] == ["Calculator"] and found[0]["found"]


# ---------------- running tools by hand ----------------
def test_a_tool_runs_through_the_guard_and_is_logged(dash):
    r = dash.client.post("/api/job", json={"tool": "jot", "args": {"text": "from the apps view"}, "app": "tools", "wait": 5})
    assert r.status_code == 200
    j = r.json() if r.json()["state"] == "done" else finished(dash, r.json()["id"])
    assert j["state"] == "done" and j["app"] == "tools"
    assert (dash.ws / "note.txt").read_text() == "from the apps view"
    log = [json.loads(x) for x in (dash.tmp / "data" / "actions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert log[-1]["tool"] == "jot" and log[-1]["decision"] == "allowed"
    # JARVIS hears about it next time, so "what did I just do?" works
    wait_for(lambda: "Apps view" in dash.core.agent.last_steps)
    # a run started by hand on the dashboard must NOT also be listed as one JARVIS did on its own
    assert not any(j.get("via") == "jarvis" for j in dash.client.get("/api/jobs").json()["jobs"])


def test_a_tool_jarvis_runs_itself_shows_on_the_apps_view(dash):
    # A tool JARVIS runs from voice or chat goes through the agent's on_tool / on_tool_done hooks
    # (not /api/job), and should appear on the Apps view as its own card, tagged as JARVIS's doing.
    core = dash.core
    core.agent.registry.add(Tool("sketch", "Draw.", params([]), lambda ctx: "drew it"))
    core.on_tool("sketch", "Sketch the layout")
    core.on_tool_done("sketch", "Sketch the layout", "Made layout.png. drew it")
    mine = [j for j in dash.client.get("/api/jobs").json()["jobs"] if j.get("via") == "jarvis"]
    assert mine and mine[0]["tool"] == "sketch"
    assert mine[0]["app"] == "sketch" and mine[0]["state"] == "done"  # mapped to its screen
    assert mine[0]["summary"] == "Sketch the layout"
    # a refused step is not something he did, so it leaves no card
    core.on_tool("sketch", "Sketch again")
    core.on_tool_done("sketch", "Sketch again", "DENIED: not allowed")
    assert len([j for j in dash.client.get("/api/jobs").json()["jobs"] if j.get("via") == "jarvis"]) == 1


def test_unknown_tools_and_bad_arguments_are_refused(dash):
    assert dash.client.post("/api/job", json={"tool": "nope", "args": {}}).status_code == 400
    assert dash.client.post("/api/job", json={"tool": "jot", "args": "text"}).status_code == 400


def test_a_risky_tool_still_asks_and_no_stops_it(dash):
    r = dash.client.post("/api/job", json={"tool": "launch", "args": {"what": "rocket"}})
    pending = wait_for(lambda: dash.client.get("/api/status").json()["pending"])
    assert "rocket" in pending[0]["summary"]
    # the question belongs to that run, so the Apps card can show Allow and Refuse itself
    assert pending[0]["job"] == r.json()["id"]
    job = wait_for(lambda: next((j for j in dash.client.get("/api/jobs").json()["jobs"]
                                 if j["id"] == r.json()["id"] and j.get("ask")), None))
    assert job["ask"]["id"] == pending[0]["id"] and "rocket" in job["ask"]["summary"]
    dash.client.post("/api/confirm", json={"id": pending[0]["id"], "allow": False})
    j = finished(dash, r.json()["id"])
    assert j["state"] == "failed" and j["result"].startswith("DENIED") and not j.get("ask")


def test_hard_blocks_hold_for_runs_by_hand(dash):
    r = dash.client.post("/api/job", json={"tool": "run_shell", "args": {"command": "diskpart"}, "wait": 5})
    j = r.json() if r.json()["state"] != "queued" else finished(dash, r.json()["id"])
    assert j["state"] == "failed" and j["result"].startswith("BLOCKED")


def test_form_values_become_numbers_and_empty_ones_are_left_out(dash):
    r = dash.client.post("/api/job", json={"tool": "calculate", "args": {"expression": "2*21", "junk": ""}, "wait": 5})
    assert r.json()["state"] == "done" and "42" in r.json()["result"]
    tool = dash.core.agent.registry.get("materials")
    assert Core._clean_args(tool, {"kind": "paint", "length": "4", "ceiling": "true", "coats": "", "waste": None}) == \
        {"kind": "paint", "length": 4.0, "ceiling": True}


def test_what_he_typed_counts_as_his_words_for_the_tool(dash):
    r = dash.client.post("/api/job", json={"tool": "echo_request", "args": {"text": "ask me before you email anyone"}, "wait": 5})
    j = r.json() if r.json()["state"] == "done" else finished(dash, r.json()["id"])
    assert j["result"] == "request=ask me before you email anyone"
    assert dash.core.agent.ctx.request == ""


def test_a_waiting_job_can_be_cancelled(dash):
    first = dash.client.post("/api/job", json={"tool": "slow", "args": {}}).json()
    second = dash.client.post("/api/job", json={"tool": "jot", "args": {"text": "never"}}).json()
    assert second["state"] == "queued"
    assert dash.client.post("/api/job/cancel", json={"id": second["id"]}).json()["ok"]
    dash.gate.set()
    assert finished(dash, first["id"])["result"] == "slept"
    assert finished(dash, second["id"])["state"] == "cancelled"
    assert not (dash.ws / "note.txt").exists()


def test_programs_folders_and_files_open_by_id_or_path(dash, monkeypatch):
    monkeypatch.setattr(apps, "programs", lambda cfg, check=None, fresh=False: [
        {"id": "notepad", "name": "Notepad", "group": "Windows", "target": "notepad.exe", "found": True}])
    assert dash.client.post("/api/apps/open", json={"id": "notepad"}).json()["state"] == "done"
    assert dash.client.post("/api/apps/open", json={"id": "rm -rf"}).status_code == 404
    assert dash.client.post("/api/apps/open", json={"folder": "pictures"}).json()["state"] == "done"
    assert (dash.ws / "pictures").is_dir()  # made on first use, so Explorer has somewhere to open
    pic = dash.ws / "a.png"
    pic.write_bytes(b"x")
    assert dash.client.post("/api/apps/open", json={"path": str(pic)}).json()["state"] == "done"
    assert dash.opened == ["notepad.exe", str(dash.ws / "pictures"), str(pic)]


# ---------------- files ----------------
def test_the_files_screen_hides_keys_and_keeps_out_of_the_data_folder(dash):
    (dash.ws / "pics").mkdir()
    (dash.ws / "telegram.key").write_text("secret")
    (dash.ws / "lol passes.txt").write_text("secret")
    (dash.ws / "notes.txt").write_text("hello")
    listing = dash.client.get("/api/apps/list", params={"path": str(dash.ws)}).json()
    names = [i["name"] for i in listing["items"]]
    assert names[0] == "pics" and "notes.txt" in names
    assert "telegram.key" not in names and "lol passes.txt" not in names
    assert dash.client.get("/api/apps/list", params={"path": str(dash.tmp / "data")}).status_code == 403
    assert dash.client.get("/api/apps/list", params={"path": str(dash.tmp / "nope")}).status_code == 404
    assert dash.client.get("/api/apps/text", params={"path": str(dash.ws / "notes.txt")}).json()["text"] == "hello"
    assert dash.client.get("/api/apps/text", params={"path": str(dash.ws / "lol passes.txt")}).status_code == 404


def test_pictures_and_clips_are_served_in_ranges_from_his_folders_only(dash):
    pic = dash.ws / "cat.png"
    pic.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4)
    whole = dash.client.get("/api/file", params={"path": str(pic)})
    assert whole.status_code == 200 and whole.headers["content-type"] == "image/png" and whole.content == pic.read_bytes()
    part = dash.client.get("/api/file", params={"path": str(pic)}, headers={"Range": "bytes=8-15"})
    assert part.status_code == 206 and part.content == pic.read_bytes()[8:16]
    assert part.headers["content-range"] == f"bytes 8-15/{pic.stat().st_size}"
    assert httpx.get(dash.url + "api/file", params={"path": str(pic)}).status_code == 401  # needs the token
    assert httpx.get(dash.url + "api/file", params={"path": str(pic), "token": dash.token}).status_code == 200
    outside = dash.tmp / "other.png"
    outside.write_bytes(b"x")
    (dash.tmp / "data").mkdir(exist_ok=True)
    inside_data = dash.tmp / "data" / "shot.png"
    inside_data.write_bytes(b"x")
    exe = dash.ws / "tool.exe"
    exe.write_bytes(b"MZ")
    for p in (outside, inside_data, exe):
        assert dash.client.get("/api/file", params={"path": str(p)}).status_code == 404


def test_picture_previews_are_small_jpegs(dash):
    from PIL import Image

    pic = dash.ws / "big.png"
    Image.new("RGB", (1200, 800), (40, 200, 255)).save(pic)
    r = dash.client.get("/api/file", params={"path": str(pic), "thumb": "1"})
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(r.content)) as img:
        assert max(img.size) <= 360


def test_recent_files_and_what_a_job_made(dash, tmp_path):
    folder = dash.ws / "My Pictures"
    folder.mkdir()
    pic = folder / "lighthouse at dusk.png"
    pic.write_bytes(b"x")
    assert apps.paths_in(f"Made a picture, saved to {pic}. Open it.") == [str(pic)]
    assert apps.paths_in(f"Saved to {tmp_path / 'missing.png'}") == []
    since = time.time() - 5
    found = apps.files_after(dash.core.agent.ctx, since, "")
    assert any(f["name"] == "lighthouse at dusk.png" and f["kind"] == "image" for f in found)
    recent = dash.client.get("/api/apps/files", params={"folder": "workspace"}).json()["files"]
    assert recent[0]["name"] == "lighthouse at dusk.png"
    assert dash.client.get("/api/apps/files", params={"folder": "../../etc"}).status_code == 404


def test_the_page_has_the_apps_view(dash):
    page = dash.client.get("/").text
    assert 'id="appsview"' in page and 'href="#apps"' in page and "/static/apps.js?v=" in page and "__V__" not in page
    js = httpx.get(dash.url + "static/apps.js")
    assert js.status_code == 200 and "/api/job" in js.text
    assert httpx.get(dash.url + "static/apps.css").status_code == 200


def test_every_app_and_button_has_an_icon(dash):
    """The page loads the icon set and the app list, and no picture it asks for is missing from the set."""
    page = dash.client.get("/").text
    assert "/static/icons.js?v=" in page and "/static/catalog.js?v=" in page
    assert page.index("/static/icons.js") < page.index("/static/catalog.js") < page.index("/static/apps.js")
    icons = httpx.get(dash.url + "static/icons.js").text
    catalog = httpx.get(dash.url + "static/catalog.js").text
    have = set(re.findall(r'^\s*"([a-z0-9-]+)":', icons, re.M))
    apps_js = httpx.get(dash.url + "static/apps.js").text
    wanted = set(re.findall(r'"[^"]*",\s*"([a-z0-9-]+)"\]', catalog))        # the last field of each app
    wanted |= set(re.findall(r'data-icon="([a-z0-9-]+)"', page))
    wanted |= set(re.findall(r'\bicon\("([a-z0-9-]+)"', page + apps_js))
    assert len(re.findall(r'\["[a-z0-9]+", "[A-Z0-9]+", ', catalog)) == 31
    assert wanted and not wanted - have, f"missing icons: {sorted(wanted - have)}"


def test_dashboard_only_tools_check_their_input(dash, tmp_path):
    ctx = dash.core.agent.ctx
    assert apps._open_web(ctx, "javascript:alert(1)").startswith("ERROR")
    assert apps._open_with(ctx, "blender", str(tmp_path / "missing.blend")).startswith("ERROR")
    blocked = dash.core.agent.guard.run(dash.core.extra_tools["open_with"], {"program": "blender", "path": str(dash.tmp / "data" / "x.blend")})
    assert blocked.startswith("BLOCKED")
