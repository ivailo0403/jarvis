"""Dashboard tests: the local web server, its lock-down, chat, live events and the "may I?" flow."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import httpx
import pytest

from jarvis.agent import Agent
from jarvis.brain.base import BrainReply, ToolCall
from jarvis.config import DEFAULTS
from jarvis.dashboard.core import Core
from jarvis.dashboard.power import Power
from jarvis.dashboard.server import Dashboard
from jarvis.memory.local import LocalMemory
from jarvis.tools import Guard, ToolContext, build_registry
from jarvis.tools.registry import Risk, Tool, params


class ScriptedBrain:
    name = "fake"
    model = "test-model"

    def __init__(self, replies):
        self.replies = list(replies)

    def available(self):
        return True

    def chat(self, messages, tools):
        return self.replies.pop(0) if self.replies else BrainReply("Nothing more to say.")


def parts(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    mem = LocalMemory(tmp_path / "mem.sqlite3")
    ctx = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=DEFAULTS, memory=mem)
    guard = Guard(ctx, lambda summary: False, tmp_path / "data" / "actions.jsonl")
    brain = ScriptedBrain([])
    registry = build_registry(DEFAULTS)
    # Two tools of our own, so these tests don't depend on which real actions ask first.
    registry.add(Tool("jot", "Write a note.", params(["text"], text={"type": "string"}),
                      lambda ctx, text: str((ws / "note.txt").write_text(text)), describe=lambda a: f"Jot down: {a['text']}"))
    registry.add(Tool("launch", "Start a long job.", params(["what"], what={"type": "string"}),
                      lambda ctx, what: f"launched {what}", risk=Risk.CONFIRM, never_auto=True,
                      describe=lambda a: f"Launch {a['what']}"))
    agent = Agent(brain, mem, registry, guard, ctx, DEFAULTS)
    power = Power({"services": []}, {"root": tmp_path, "data": tmp_path, "home": tmp_path}, tmp_path / "logs")
    return agent, power, brain, ws


def serve(d, brain, ws):
    d.start_in_thread()
    d.brain = brain
    d.ws = ws
    d.client = httpx.Client(base_url=d.url, headers={"X-JARVIS-Token": d.token}, timeout=10)
    return d


@pytest.fixture
def dash(tmp_path: Path):
    agent, power, brain, ws = parts(tmp_path)
    core = Core(agent, DEFAULTS, confirm_timeout=5)
    d = serve(Dashboard(core, power, voice=None, port=0), brain, ws)
    yield d
    d.client.close()
    d.stop()
    core.close()


def wait_for(fn, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("timed out")


def roles(d):
    return [m["role"] for m in d.client.get("/api/state").json()["transcript"]]


# ---------------- lock-down ----------------
def test_page_carries_the_token_and_safe_headers(dash):
    r = httpx.get(dash.url)
    assert r.status_code == 200 and dash.token in r.text and "__TOKEN__" not in r.text
    assert r.headers["X-Frame-Options"] == "DENY" and "default-src 'self'" in r.headers["Content-Security-Policy"]


def test_an_open_page_knows_its_build_and_sees_a_newer_one(dash):
    page = httpx.get(dash.url).text
    built = dash.static_version()
    assert f'const PAGE_V = "{built}"' in page and "__V__" not in page
    assert dash.client.get("/api/status").json()["page"] == built
    assert dash.client.get("/api/state").json()["page"] == built


def test_api_needs_the_token(dash):
    assert httpx.get(dash.url + "api/state").status_code == 401
    assert httpx.post(dash.url + "api/chat", json={"text": "hi"}).status_code == 401
    assert httpx.get(dash.url + "api/state", headers={"X-JARVIS-Token": "wrong"}).status_code == 401
    assert dash.client.get("/api/state").status_code == 200


def test_other_sites_are_refused_even_with_the_token(dash):
    # A website that points its own domain at 127.0.0.1 arrives with its own Host header.
    evil_host = {"Host": "evil.example:%d" % dash.port, "X-JARVIS-Token": dash.token}
    assert httpx.get(dash.url + "api/state", headers=evil_host).status_code == 403
    assert httpx.get(dash.url, headers={"Host": "evil.example"}).status_code == 403
    evil_origin = {"Origin": "https://evil.example", "X-JARVIS-Token": dash.token}
    assert httpx.post(dash.url + "api/chat", json={"text": "hi"}, headers=evil_origin).status_code == 403


def test_static_files_cannot_escape_the_folder(dash):
    assert httpx.get(dash.url + "static/fonts/JetBrainsMono.woff2").status_code == 200
    for path in ("static/../server.py", "static/..%2Fserver.py", "static/%2e%2e/core.py", "static/index.html"):
        assert httpx.get(dash.url + path).status_code == 404


def test_health_is_open_but_says_nothing_private(dash):
    r = httpx.get(dash.url + "health")
    assert r.json() == {"status": "ok", "app": "jarvis-dashboard"}


# ---------------- conversation ----------------
def test_chat_runs_tools_and_shows_them(dash):
    dash.brain.replies += [
        BrainReply("", [ToolCall("1", "jot", {"text": "hi"})]),
        BrainReply("Done, sir."),
    ]
    assert dash.client.post("/api/chat", json={"text": "make a note"}).status_code == 202
    wait_for(lambda: roles(dash)[-1:] == ["jarvis"])
    st = dash.client.get("/api/state").json()
    assert [m["role"] for m in st["transcript"]] == ["user", "tool", "jarvis"]
    assert st["transcript"][1]["text"] == "Jot down: hi"
    assert st["transcript"][-1]["text"] == "Done, sir." and st["state"] == "idle"
    assert (dash.ws / "note.txt").read_text() == "hi"
    log = dash.client.get("/api/log").json()["actions"]
    assert log[0]["tool"] == "jot" and log[0]["decision"] == "allowed"


def test_empty_and_bad_requests(dash):
    assert dash.client.post("/api/chat", json={"text": "  "}).status_code == 400
    assert dash.client.post("/api/chat", content=b"not json").status_code == 400
    assert dash.client.post("/api/chat", json={"text": "look", "image": "not base64!!"}).status_code == 400
    assert dash.client.post("/api/nope", json={}).status_code == 404
    assert dash.client.post("/api/confirm", json={"id": "missing", "allow": True}).status_code == 404


def test_a_photo_attached_in_chat_reaches_the_agent(dash):
    import base64
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (12, 12), (0, 140, 0)).save(buf, "PNG")  # a green square, as raw file bytes
    b64 = base64.b64encode(buf.getvalue()).decode()

    dash.brain.replies.append(BrainReply("A green square, sir."))
    assert dash.client.post("/api/chat", json={"text": "what colour?", "image": b64}).status_code == 202
    wait_for(lambda: roles(dash)[-1:] == ["jarvis"])

    # The photo rides on the user message in the agent's history, normalised to JPEG by from_bytes.
    with_photo = [m for m in dash.core.agent.history if m["role"] == "user" and m.get("image")]
    assert with_photo and with_photo[-1]["image"]["media_type"] == "image/jpeg"

    # The transcript only marks that a photo came, never the base64 itself.
    user = [m for m in dash.client.get("/api/state").json()["transcript"] if m["role"] == "user"][-1]
    assert user.get("photo") is True and "image" not in user


def test_recolour_endpoint_runs_the_tool_on_a_photo_and_mask(dash):
    import base64
    import io

    import numpy as np
    from PIL import Image

    img = np.full((60, 60, 3), 240, np.uint8)
    img[10:40, 10:40] = (180, 40, 40)
    pb = io.BytesIO()
    Image.fromarray(img, "RGB").save(pb, "PNG")
    mk = np.zeros((60, 60), np.uint8)
    mk[10:40, 10:40] = 255
    mb = io.BytesIO()
    Image.fromarray(mk, "L").save(mb, "PNG")
    r = dash.client.post("/api/recolour", json={"photo": base64.b64encode(pb.getvalue()).decode(),
                                                "mask": base64.b64encode(mb.getvalue()).decode(),
                                                "colour": "navy", "wait": 10})
    assert r.status_code == 200 and "error" not in r.json()
    assert dash.client.post("/api/recolour", json={"photo": "x", "mask": "y", "colour": ""}).status_code == 400
    assert dash.client.post("/api/recolour", json={"photo": "!!bad", "mask": "!!bad", "colour": "navy"}).status_code == 400


def run_until_asked(dash, what):
    dash.brain.replies += [BrainReply("", [ToolCall("1", "launch", {"what": what})]), BrainReply("As you wish.")]
    dash.client.post("/api/chat", json={"text": "do it"})
    return wait_for(lambda: dash.client.get("/api/status").json()["pending"])[0]


def test_risky_action_waits_for_allow(dash):
    ask = run_until_asked(dash, "the backup")
    assert "Launch the backup" in ask["summary"]
    assert dash.client.post("/api/chat", json={"text": "another"}).status_code == 409  # still busy
    assert dash.client.post("/api/confirm", json={"id": ask["id"], "allow": True}).json()["ok"]
    wait_for(lambda: roles(dash)[-1:] == ["jarvis"])
    rows = [json.loads(l) for l in dash.core.agent.guard.log_path.read_text().splitlines()]
    assert rows[-1]["decision"] == "approved" and "launched the backup" in rows[-1]["result"]


def test_risky_action_refused(dash):
    ask = run_until_asked(dash, "the cleanup")
    dash.client.post("/api/confirm", json={"id": ask["id"], "allow": False})
    wait_for(lambda: roles(dash)[-1:] == ["jarvis"])
    rows = [json.loads(l) for l in dash.core.agent.guard.log_path.read_text().splitlines()]
    assert rows[-1]["decision"] == "denied"
    assert dash.client.get("/api/status").json()["pending"] == []


def test_no_answer_counts_as_no(dash):
    dash.core.confirm_timeout = 0.3
    run_until_asked(dash, "something ignored")
    wait_for(lambda: roles(dash)[-1:] == ["jarvis"])
    rows = [json.loads(l) for l in dash.core.agent.guard.log_path.read_text().splitlines()]
    assert rows[-1]["decision"] == "denied"


def test_live_events_stream(dash):
    seen = []

    def listen():
        with httpx.stream("GET", dash.url + "api/events", params={"token": dash.token}, timeout=10) as r:
            for line in r.iter_lines():
                if line.startswith("data: "):
                    seen.append(json.loads(line[6:]))
                    if seen[-1].get("role") == "jarvis":
                        return

    t = threading.Thread(target=listen, daemon=True)
    t.start()
    wait_for(lambda: dash.core.hub._subs)
    dash.brain.replies.append(BrainReply("Good evening."))
    dash.client.post("/api/chat", json={"text": "hello"})
    t.join(5)
    kinds = [(e["type"], e.get("role") or e.get("state")) for e in seen]
    assert ("message", "user") in kinds and ("state", "thinking") in kinds and kinds[-1] == ("message", "jarvis")
    assert httpx.get(dash.url + "api/events").status_code == 401


def test_memory_remember_search_and_new_conversation(dash):
    assert dash.client.post("/api/remember", json={"fact": "The user drinks black coffee"}).json()["ok"]
    found = dash.client.get("/api/memory", params={"q": "coffee"}).json()["memories"]
    assert any("black coffee" in m for m in found)
    dash.brain.replies.append(BrainReply("Hello."))
    dash.client.post("/api/chat", json={"text": "hi"})
    wait_for(lambda: roles(dash)[-1:] == ["jarvis"])
    assert dash.client.post("/api/new", json={}).json()["ok"]
    assert dash.client.get("/api/state").json()["transcript"] == [] and dash.core.agent.history == []


def test_memory_panel_lists_what_is_stored_without_a_search(dash):
    # A broad search can miss a memory that an exact one finds; opening the panel must not look empty.
    for fact in ("Zebra crossing rule", "Quiet hours start at ten"):
        dash.client.post("/api/remember", json={"fact": fact})
    shown = dash.client.get("/api/memory").json()["memories"]
    assert shown[:2] == ["Fact: Quiet hours start at ten", "Fact: Zebra crossing rule"]  # newest first

    class SearchOnly:  # a store that can only search still works
        name = "search-only"

        def recall(self, query, limit=5):
            return [f"hit for {query}"][:limit]

    dash.core.agent.memory, real = SearchOnly(), dash.core.agent.memory
    try:
        assert dash.core.memories("")[0].startswith("hit for the user's")
        assert dash.core.memories("tea") == ["hit for tea"]
    finally:
        dash.core.agent.memory = real


def test_slash_commands_in_chat(dash):
    dash.client.post("/api/chat", json={"text": "/remember my mic is a Trust GXT"})
    wait_for(lambda: roles(dash)[-1:] == ["jarvis"])
    assert any("Trust GXT" in m for m in dash.core.memories("mic"))


def test_voice_toggle_and_status_shape(dash):
    assert dash.client.post("/api/speak", json={"on": False}).json() == {"speak": False}
    st = dash.client.get("/api/status").json()
    assert {"state", "services", "vitals", "pending", "speak", "voice_ready"} <= set(st)
    assert st["vitals"]["ram_total"] > 0 and 0 <= st["vitals"]["cpu"] <= 100
    assert dash.client.post("/api/listen/start", json={}).status_code == 409  # voice isn't loaded in tests


def test_sleep_only_touches_its_own_servers(tmp_path):
    power = Power({"services": [{"name": "brain", "health": "http://127.0.0.1:9/health",
                                 "command": [str(tmp_path / "not-there.exe")]}]},
                  {"root": tmp_path, "data": tmp_path, "home": tmp_path}, tmp_path / "logs")
    assert power._owned_pids(power.services[0]) == []
    assert power.sleep() == {"brain": True}
    assert power.service_status() == [{"name": "brain", "up": False, "starting": False}]


# ---------------- one thread, stop, start-up, quit ----------------
def test_everything_the_agent_does_runs_on_one_thread(dash):
    # Browser automation only works if the thread that opened the browser makes every later call.
    seen = []
    dash.core.agent.registry.add(Tool("where", "test", params([]), lambda ctx: str(seen.append(threading.get_ident()))))
    for _ in range(3):  # three requests, each arriving on its own web-server thread
        dash.brain.replies[:] = [BrainReply("", [ToolCall("1", "where", {})]), BrainReply("ok")]
        n = len(roles(dash))
        assert dash.client.post("/api/chat", json={"text": "where are you"}).status_code == 202
        wait_for(lambda: len(roles(dash)) == n + 3)
    assert dash.core.chat("and from a plain call")["answer"]  # e.g. the push-to-talk thread
    dash.brain.replies[:] = [BrainReply("", [ToolCall("1", "where", {})]), BrainReply("ok")]
    dash.core.chat("once more")
    assert len(seen) == 4 and set(seen) == {dash.core._worker.ident}


def test_stop_ends_the_request_before_the_next_action(dash):
    started, gate = threading.Event(), threading.Event()

    def slow(ctx):
        started.set()
        gate.wait(5)
        return "ok"

    dash.core.agent.registry.add(Tool("slow", "test", params([]), slow))
    dash.brain.replies += [BrainReply("", [ToolCall("1", "slow", {})]),
                           BrainReply("", [ToolCall("2", "jot", {"text": "must not be written"})]),
                           BrainReply("never said")]
    assert dash.client.post("/api/stop", json={}).json() == {"stopping": False}  # nothing to stop yet
    dash.client.post("/api/chat", json={"text": "do two things"})
    assert started.wait(5)
    assert dash.client.post("/api/stop", json={}).json() == {"stopping": True}
    gate.set()
    wait_for(lambda: roles(dash)[-1:] == ["jarvis"])
    assert dash.client.get("/api/state").json()["transcript"][-1]["text"] == "Stopped."
    assert not (dash.ws / "note.txt").exists()
    # The model's history is left well-formed: no tool call without its result.
    history = dash.core.agent.history
    assert [m["role"] for m in history] == ["user", "assistant"] and "tool_calls" not in history[-1]
    dash.brain.replies[:] = [BrainReply("Back to work.")]
    dash.client.post("/api/chat", json={"text": "hello"})
    wait_for(lambda: dash.client.get("/api/state").json()["transcript"][-1]["text"] == "Back to work.")


def test_stop_refuses_a_waiting_question(dash):
    run_until_asked(dash, "the cleanup")
    assert dash.client.post("/api/stop", json={}).json() == {"stopping": True}
    wait_for(lambda: roles(dash)[-1:] == ["jarvis"])
    rows = [json.loads(l) for l in dash.core.agent.guard.log_path.read_text().splitlines()]
    assert rows[-1]["decision"] == "denied" and dash.client.get("/api/status").json()["pending"] == []


def test_new_conversation_waits_its_turn(dash):
    ask = run_until_asked(dash, "a long job")
    assert dash.client.post("/api/new", json={}).status_code == 409
    dash.client.post("/api/confirm", json={"id": ask["id"], "allow": False})
    wait_for(lambda: roles(dash)[-1:] == ["jarvis"])
    assert dash.client.post("/api/new", json={}).status_code == 200


def test_page_opens_before_jarvis_is_ready(tmp_path):
    agent, power, brain, ws = parts(tmp_path)
    d = serve(Dashboard(None, power, port=0), brain, ws)
    try:
        assert httpx.get(d.url).status_code == 200
        st = d.client.get("/api/state").json()
        assert st["booting"] is True and st["transcript"] == [] and st["state"] == "idle"
        assert d.client.post("/api/chat", json={"text": "hi"}).status_code == 503
        assert d.client.get("/api/log").json() == {"actions": []}
        d.note("starting brain")
        assert d.client.get("/api/status").json()["boot_note"] == "starting brain"
        core = Core(agent, DEFAULTS, hub=d.hub)
        d.attach(core)
        assert d.client.get("/api/status").json()["booting"] is False
        brain.replies.append(BrainReply("At your service."))
        assert d.client.post("/api/chat", json={"text": "hi"}).status_code == 202
        wait_for(lambda: roles(d)[-1:] == ["jarvis"])
        core.close()
    finally:
        d.client.close()
        d.stop()


def test_a_failed_start_is_reported(tmp_path):
    agent, power, brain, ws = parts(tmp_path)
    d = serve(Dashboard(None, power, port=0), brain, ws)
    try:
        d.fail("RuntimeError: no model file")
        st = d.client.get("/api/status").json()
        assert st["booting"] is True and st["boot_error"] == "RuntimeError: no model file"
    finally:
        d.client.close()
        d.stop()
        agent.memory.close()


def test_quit_turns_everything_off(dash):
    slept = []
    dash.power.sleep = lambda: slept.append(True)
    assert dash.client.post("/api/quit", json={}).status_code == 202
    wait_for(lambda: dash.quitting)
    assert dash.core._closed and slept == [True]
    with pytest.raises(httpx.HTTPError):
        httpx.get(dash.url + "health", timeout=1)


def test_memory_gets_time_to_learn_before_its_server_is_stopped(dash):
    order = []

    class Settling(FakeStore):
        def commit(self):
            order.append("commit")

        def settle(self, timeout):
            order.append("settle")

    dash.core.agent.memory.close()
    dash.core.agent.memory = Settling()
    dash.power.cfg["services"] = [{"name": "brain", "health": "http://127.0.0.1:9/health", "command": ["x"]}]
    dash.power.sleep = lambda: order.append("servers stopped")
    assert dash.client.post("/api/sleep", json={}).status_code == 202
    wait_for(lambda: "servers stopped" in order)
    assert order == ["commit", "settle", "servers stopped"]
    wait_for(lambda: not dash.power.changing)
    del order[:]
    from jarvis.dashboard.__main__ import running

    assert running(dash.url) == "ok" and running("http://127.0.0.1:9/") == ""
    assert dash.client.post("/api/quit", json={}).status_code == 202
    wait_for(lambda: dash.quitting)
    assert order == ["commit", "settle", "servers stopped"]


def test_quit_can_leave_the_helper_servers_running(dash):
    slept = []
    dash.power.sleep = lambda: slept.append(True)
    assert dash.client.post("/api/quit", json={"servers": "keep"}).status_code == 202
    wait_for(lambda: dash.quitting)
    assert dash.core._closed and slept == []


# ---------------- memory that joins after the start ----------------
class FakeStore:
    name = "openviking"

    def __init__(self):
        self.turns, self.facts, self.closed = [], [], False

    def record(self, role, text):
        self.turns.append((role, text))

    def remember(self, fact):
        self.facts.append(fact)

    def recall(self, query, limit=5):
        return []

    def recent(self, limit=12):
        return [f"Fact: {f}" for f in self.facts][::-1]

    def commit(self):
        pass

    def close(self):
        self.closed = True


def test_real_memory_takes_over_and_gets_what_was_said_meanwhile(dash):
    old = dash.core.agent.memory
    old.remember("something from an earlier day")  # before this start: must not be carried over
    time.sleep(0.05)  # Windows' clock moves in steps of about 15 ms
    dash.core.started = time.time()
    dash.brain.replies.append(BrainReply("Good evening."))
    dash.core.chat("hello there")
    dash.client.post("/api/remember", json={"fact": "The user likes tea"})
    dash.core.set_memory_note("Long-term memory is still starting. It joins in a moment.")
    assert dash.client.get("/api/status").json()["memory_note"].startswith("Long-term memory is still starting")

    store = FakeStore()
    dash.core.adopt_memory(store)
    assert store.turns == [("user", "hello there"), ("assistant", "Good evening.")]
    assert store.facts == ["The user likes tea"]
    assert dash.core.agent.memory is store and dash.core.agent.ctx.memory is store
    st = dash.client.get("/api/status").json()
    assert st["memory"] == "openviking" and st["memory_note"] == ""
    assert dash.client.get("/api/memory").json()["memories"] == ["Fact: The user likes tea"]
    with pytest.raises(Exception):  # the stand-in was closed
        old.recall("anything")
    dash.core.agent.memory = old.__class__(old.path)  # give the fixture something to close


class SlowPower(Power):
    """Pretend servers: the brain needs a moment, the memory server needs longer (or never comes)."""

    def __init__(self, tmp_path, memory_comes=True):
        cfg = {"services": [{"name": "brain", "health": "http://127.0.0.1:11434/health", "command": ["x"]},
                            {"name": "memory", "health": "http://127.0.0.1:1933/health", "command": ["x"]}]}
        super().__init__(cfg, {"root": tmp_path, "data": tmp_path, "home": tmp_path}, tmp_path / "logs")
        self.up, self.memory_comes = set(), memory_comes

    def wake(self, say=lambda m: None):
        self.starting = {"brain", "memory"}
        time.sleep(0.3)
        self.up.add("brain")
        self.starting.discard("brain")
        time.sleep(0.8)
        if self.memory_comes:
            self.up.add("memory")
        self.starting.discard("memory")
        return {"brain": True, "memory": self.memory_comes}


def start_up(tmp_path, monkeypatch, power, store):
    import copy

    import jarvis.__main__  # noqa: F401  (loaded first, so build() keeps the real build_memory)
    import jarvis.dashboard.__main__ as launcher
    import jarvis.memory
    import jarvis.services

    cfg = copy.deepcopy(DEFAULTS)
    cfg["paths"] = {"data": str(tmp_path / "data"), "workspace": str(tmp_path / "ws")}
    cfg["files"]["allowed_roots"] = [str(tmp_path / "ws")]
    cfg["services"] = power.cfg["services"]
    cfg["voice"]["tts"]["enabled"] = False
    up = lambda url, timeout=2.0: ("1933" in url and "memory" in power.up) or ("11434" in url and "brain" in power.up)
    monkeypatch.setattr(jarvis.services, "ready", up)
    monkeypatch.setattr("jarvis.dashboard.power.ready", up)  # or a real server on this PC answers
    monkeypatch.setattr(jarvis.memory, "build_memory", lambda cfg, data: store)
    monkeypatch.setattr(launcher, "MEMORY_POLL", 0.05)
    monkeypatch.setattr(launcher, "MEMORY_PATIENCE", 0.2)
    d = Dashboard(None, power, port=0)
    began = time.time()
    threading.Thread(target=launcher.bring_up, args=(cfg, d, power, False), daemon=True).start()
    wait_for(lambda: d.core is not None)
    return d, time.time() - began


def test_jarvis_is_ready_when_the_brain_is_and_memory_joins_later(tmp_path, monkeypatch):
    power, store = SlowPower(tmp_path), FakeStore()
    d, took = start_up(tmp_path, monkeypatch, power, store)
    try:
        assert 0.25 < took < 1.0  # after the brain (0.3 s), not after the memory server (1.1 s)
        assert d.core.agent.memory.name == "local" and "still starting" in d.core.memory_note
        assert d.status()["services"][1] == {"name": "memory", "up": False, "starting": True}
        wait_for(lambda: d.core.agent.memory is store)
        assert d.core.memory_note == "" and not d.core.memory_warn
    finally:
        d.core.close()
        d.httpd.server_close()


def test_a_memory_server_that_never_comes_is_said_plainly(tmp_path, monkeypatch):
    power = SlowPower(tmp_path, memory_comes=False)
    d, _ = start_up(tmp_path, monkeypatch, power, FakeStore())
    try:
        wait_for(lambda: d.core.memory_warn)
        assert "simple local memory" in d.core.memory_note and d.core.agent.memory.name == "local"
    finally:
        d.core.close()
        d.httpd.server_close()


def test_jarvis_remembers_what_it_did_even_after_stop(dash):
    started, gate = threading.Event(), threading.Event()

    def slow(ctx):
        started.set()
        gate.wait(5)
        return "ok"

    dash.core.agent.registry.add(Tool("slow", "test", params([]), slow))
    dash.brain.replies += [BrainReply("", [ToolCall("1", "slow", {})]), BrainReply("", [ToolCall("2", "slow", {})])]
    dash.client.post("/api/chat", json={"text": "type slate"})
    assert started.wait(5)
    dash.client.post("/api/stop", json={})
    gate.set()
    wait_for(lambda: roles(dash)[-1:] == ["jarvis"])
    seen = []
    dash.brain.chat = lambda messages, tools: seen.append(messages) or BrainReply("I ran slow, then you stopped me.")
    dash.core.chat("why did you do that?")
    question = seen[0][-1]["content"]
    assert "Your steps for the previous question (the user stopped you): slow()" in question


class FakeSpeaker:
    def __init__(self):
        self.said, self.playing = [], threading.Event()

    def synth(self, text):
        return text, 1

    def play(self, audio, rate):
        self.said.append(audio)
        self.playing.set()

    def wait(self):
        end = time.time() + 2  # "plays" for up to 2 s, or until hushed
        while self.playing.is_set() and time.time() < end:
            time.sleep(0.01)
        self.playing.clear()

    def hush(self):
        self.playing.clear()


def test_talking_stops_the_voice_and_a_spoken_question_replaces_the_running_one(dash):
    core = dash.core
    core.speaker, core.speak_enabled = FakeSpeaker(), True
    core.say("First sentence. Second sentence that must not be said.")
    assert core.speaker.playing.wait(2)
    core.hush()  # the user pressed the talk key
    time.sleep(0.3)
    assert core.speaker.said == ["First sentence."]

    started, gate = threading.Event(), threading.Event()

    def slow(ctx):
        started.set()
        gate.wait(5)
        return "ok"

    core.agent.registry.add(Tool("slow", "test", params([]), slow))
    dash.brain.replies += [BrainReply("", [ToolCall("1", "slow", {})]), BrainReply("old answer"), BrainReply("new answer")]
    core.chat("a long job", wait=False)
    assert started.wait(5)
    threading.Timer(0.3, gate.set).start()
    out = core.chat("never mind, what time is it?", source="voice", interrupt=True)
    assert out["answer"] == "new answer"
    texts = [m["text"] for m in core.transcript if m["role"] == "jarvis"]
    assert texts[-1] == "new answer" and texts[-2] in ("Stopped.", "old answer")  # the old one ends, unspoken


def test_brain_switch_and_key_from_the_page(dash):
    from jarvis.brain.claude import ClaudeBrain

    dash.core.agent.cloud = ClaudeBrain(key_file=dash.core.agent.ctx.data_dir / "anthropic.key")
    st = dash.client.get("/api/status").json()["brain_mode"]
    assert st["mode"] == "local" and st["cloud"]["model"] == "claude-opus-5-5"
    r = dash.client.post("/api/brain", json={"mode": "auto", "model": "claude-sonnet-5-5"}).json()
    assert r["mode"] == "auto" and r["cloud"]["label"] == "Claude Sonnet 5.5"
    assert dash.client.post("/api/brain", json={"mode": "gpt"}).status_code == 400
    assert dash.client.post("/api/brain/key", json={"key": "hello"}).status_code == 400
    key = "sk-ant-api03-" + "x" * 40
    r = dash.client.post("/api/brain/key", json={"key": key})
    assert r.status_code == 200 and key not in r.text and r.json()["cloud"]["ready"]
    path = dash.core.agent.ctx.data_dir / "anthropic.key"
    assert path.read_text() == key
    assert key not in dash.client.get("/api/state").text
    dash.client.post("/api/brain/key", json={"key": ""})
    assert not path.exists()
    dash.client.post("/api/chat", json={"text": "/brain local"})
    wait_for(lambda: dash.core.agent.mode == "local")


def test_long_answers_are_spoken_piece_by_piece_without_gaps(dash):
    from jarvis.dashboard.core import _chunks

    assert _chunks("Hi. A. B. A much longer sentence that stands on its own here, at last. End.") == \
        ["Hi.", "A. B. A much longer sentence that stands on its own here, at last.", "End."]
    first = "Good evening, sir, the weather outside is cold tonight and it may well snow later on. Bye."
    assert _chunks(first) == ["Good evening, sir,", "the weather outside is cold tonight and it may well snow later on.", "Bye."]
    assert _chunks("No commas in this rather long first sentence that keeps going on and on. Ok.")[0] \
        == "No commas in this rather long first sentence that keeps going on and on."
    core = dash.core
    log = []

    class Quick(FakeSpeaker):
        def synth(self, text):
            log.append(("synth", text))
            return text, 1

        def play(self, audio, rate):
            log.append(("play", audio))
            super().play(audio, rate)

        def wait(self):
            self.playing.clear()

    core.speaker, core.speak_enabled = Quick(), True
    core.say("One. Two is a sentence that is long enough to stand alone in speech. Three.", wait=True)
    # each piece is prepared before the one before it has finished playing
    assert [k for k, _ in log] == ["synth", "play", "synth", "play", "synth", "play"]
    assert [t for k, t in log if k == "play"] == ["One.", "Two is a sentence that is long enough to stand alone in speech.", "Three."]


# ---------------- reminders ----------------
def test_reminders_panel_lists_cancels_and_gives_them(dash):
    import datetime as dt

    core = dash.core
    box = core.clock.box
    box.add(dt.datetime.now() + dt.timedelta(hours=2), "call the bank")
    listed = wait_for(lambda: dash.client.get("/api/reminders").json()["reminders"])
    assert listed[0]["text"] == "call the bank" and "(in 2 h" in listed[0]["when"]
    assert dash.client.post("/api/reminders/cancel", json={"id": listed[0]["id"]}).json() == {"ok": True}
    assert dash.client.get("/api/reminders").json()["reminders"] == []
    box.add(dt.datetime.now() - dt.timedelta(seconds=1), "stretch")
    said = wait_for(lambda: [m for m in dash.client.get("/api/state").json()["transcript"] if m.get("reminder")], 10)
    assert said[0]["role"] == "jarvis" and said[0]["text"].endswith("a reminder: stretch.")
    wait_for(lambda: "you said this reminder aloud" in core.agent.last_steps)


# ---------------- tray and start with Windows ----------------
class FakePystray:
    """Stands in for pystray: records the menu so the tests can press its items."""

    class MenuItem:
        def __init__(self, text, action, checked=None, default=False, enabled=True, **_):
            self.text, self.action, self.checked, self.default, self.enabled = text, action, checked, default, enabled

        def label(self):
            return self.text(self) if callable(self.text) else self.text

    class Menu:
        SEPARATOR = None

        def __init__(self, *items):
            self.items = [i for i in items if i is not None]

    class Icon:
        def __init__(self, name, image, title, menu):
            self.menu, self.notes, self.stopped = menu, [], False

        def run(self):
            pass

        def stop(self):
            self.stopped = True

        def notify(self, text, title):
            self.notes.append((title, text))


def test_tray_menu_switches_voice_quits_and_notifies(dash, monkeypatch):
    from jarvis import autostart
    from jarvis.dashboard.tray import Tray

    opened = []
    monkeypatch.setattr(autostart, "available", lambda: True)
    state = {"on": False}
    monkeypatch.setattr(autostart, "enabled", lambda: state["on"])
    monkeypatch.setattr(autostart, "set_enabled", lambda on: state.update(on=on) or ("on" if on else "off"))
    tray = Tray(dash, lambda: opened.append(1), pystray=FakePystray)
    items = {i.label(): i for i in tray.icon.menu.items}
    assert list(items) == ["Open JARVIS", "Voice replies", "Sleep (free the graphics card)", "Start with Windows", "Quit JARVIS"]
    items["Open JARVIS"].action()
    assert opened == [1] and items["Open JARVIS"].default
    was = dash.core.speak_enabled
    items["Voice replies"].action()
    assert dash.core.speak_enabled is (not was) and items["Voice replies"].checked(None) is (not was)
    items["Start with Windows"].action()
    assert state["on"] and tray.icon.notes == [("JARVIS", "on")]
    dash.tray = tray
    dash.attach(dash.core)  # reminders now use the tray's notification
    tray.icon.notes.clear()
    dash.core.speak_enabled = True
    dash.core.remind({"text": "stretch", "at": 0})
    assert tray.icon.notes and tray.icon.notes[0][1].endswith("a reminder: stretch.")
    # voice replies off: a quiet toast instead of the tray's balloon, which always chimes
    import jarvis.reminders as reminders

    quiet = []
    monkeypatch.setattr(reminders, "notify", lambda title, text, silent=False: quiet.append(silent))
    tray.icon.notes.clear()
    dash.core.speak_enabled = False
    dash.core.remind({"text": "drink water", "at": 0})
    assert tray.icon.notes == [] and quiet == [True]


def test_autostart_is_off_the_table_away_from_windows(monkeypatch):
    from jarvis import autostart

    if autostart.available():
        pytest.skip("on Windows the real Startup folder is used")
    assert autostart.enabled() is False and "only works on Windows" in autostart.set_enabled(True)


def test_dashboard_reports_and_switches_autostart(dash, monkeypatch):
    from jarvis import autostart

    assert dash.client.get("/api/status").json()["autostart"] in (None, False, True)
    state = {"on": False}
    monkeypatch.setattr(autostart, "available", lambda: True)
    monkeypatch.setattr(autostart, "enabled", lambda: state["on"])
    monkeypatch.setattr(autostart, "set_enabled", lambda on: state.update(on=on) or "noted")
    assert dash.client.get("/api/status").json()["autostart"] is False
    r = dash.client.post("/api/autostart", json={"on": True}).json()
    assert r == {"autostart": True, "note": "noted"}


# ---------------- answering "may I?" by voice or text ----------------
def test_a_spoken_or_typed_yes_answers_the_ask(dash):
    from jarvis.dashboard.core import yes_or_no

    assert [yes_or_no(t) for t in ("Yes, sir.", "go ahead", "Да", "nope", "don't", "open chrome", "yes open chrome now please")] == \
        [True, True, True, False, False, None, None]
    dash.brain.replies += [BrainReply("", [ToolCall("1", "launch", {"what": "rockets"})]), BrainReply("Launched.", [])]
    assert dash.client.post("/api/chat", json={"text": "launch the rockets"}).status_code == 202
    wait_for(lambda: dash.client.get("/api/state").json()["pending"])
    assert dash.client.post("/api/chat", json={"text": "Yes."}).status_code == 202  # typed, while he waits
    wait_for(lambda: dash.client.get("/api/state").json()["state"] == "idle" and roles(dash)[-1] == "jarvis")
    texts = [m["text"] for m in dash.client.get("/api/state").json()["transcript"]]
    assert "Yes." in texts and texts[-1] == "Launched."
