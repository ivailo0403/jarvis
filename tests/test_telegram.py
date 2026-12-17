"""The phone bridge: a Telegram bot of the user's own, paired by a code from the dashboard. Only paired
accounts are answered, asks come to the phone, and phone requests aren't spoken aloud at home."""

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
from jarvis.dashboard import telegram as T
from jarvis.dashboard.core import Core
from jarvis.dashboard.power import Power
from jarvis.dashboard.server import Dashboard
from jarvis.memory.local import LocalMemory
from jarvis.tools import Guard, ToolContext, build_registry
from jarvis.tools.registry import Risk, Tool, params

TOKEN = "123456789:AAEabcdefghijklmnopqrstuvwxyz0123456"
ME, STRANGER = 1111, 2222


class Brain:
    name, model = "fake", "test"

    def __init__(self):
        self.replies = []

    def available(self):
        return True

    def chat(self, messages, tools):
        return self.replies.pop(0) if self.replies else BrainReply("Nothing more to say.")


class FakeTelegram:
    """Just enough of the Bot API: getMe, getUpdates (long poll), sendMessage."""

    def __init__(self):
        self.updates: list[dict] = []
        self.sent: list[tuple[int, str]] = []
        self.next_id = 100
        self.lock = threading.Lock()

    def push(self, uid: int, text: str, chat_type: str = "private") -> None:
        with self.lock:
            self.updates.append({"update_id": self.next_id, "message": {
                "from": {"id": uid}, "chat": {"id": uid, "type": chat_type}, "text": text}})
            self.next_id += 1

    def handler(self, request: httpx.Request) -> httpx.Response:
        token, method = request.url.path.split("/bot", 1)[1].split("/")
        body = json.loads(request.content or b"{}")
        if token != TOKEN:
            return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"username": "my_jarvis_bot"}})
        if method == "sendMessage":
            self.sent.append((body["chat_id"], body["text"]))
            return httpx.Response(200, json={"ok": True, "result": {}})
        if method == "getUpdates":
            time.sleep(0.02)
            with self.lock:
                out = [u for u in self.updates if u["update_id"] >= body.get("offset", 0)]
            return httpx.Response(200, json={"ok": True, "result": out})
        return httpx.Response(404, json={"ok": False, "description": "no such method"})

    def texts(self, chat: int) -> list[str]:
        return [t for c, t in self.sent if c == chat]


def wait_for(fn, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("timed out")


@pytest.fixture
def setup(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    mem = LocalMemory(tmp_path / "mem.sqlite3")
    ctx = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=DEFAULTS, memory=mem)
    guard = Guard(ctx, lambda s: False, tmp_path / "data" / "actions.jsonl")
    reg = build_registry(DEFAULTS)
    reg.add(Tool("launch", "Start a long job.", params(["what"], what={"type": "string"}),
                 lambda ctx, what: f"launched {what}", risk=Risk.CONFIRM, never_auto=True,
                 describe=lambda a: f"Launch {a['what']}"))
    brain = Brain()
    agent = Agent(brain, mem, reg, guard, ctx, DEFAULTS)
    core = Core(agent, DEFAULTS, confirm_timeout=5)
    said = []

    class Speaker:
        def speak(self, text, *a, **k):
            said.append(text)

    core.speaker, core.speak_enabled = Speaker(), True
    core.say = lambda text, wait=False: said.append(text)
    fake = FakeTelegram()
    tg = T.Telegram(core, ctx.data_dir, client=httpx.Client(transport=httpx.MockTransport(fake.handler)))
    core.telegram = tg
    yield core, tg, fake, brain, said
    tg.stop()
    core.close()


def pair(tg, fake):
    assert tg.set_token(TOKEN)["bot"] == "my_jarvis_bot"
    code = tg.new_pair_code()["pair_code"]
    fake.push(ME, f"/pair {code}")
    wait_for(lambda: fake.texts(ME))
    assert fake.texts(ME)[0].startswith("Paired.")


def test_token_is_checked_and_kept_private(setup):
    core, tg, fake, brain, said = setup
    assert "isn't a bot token" in tg.set_token("hello")["error"]
    assert "didn't accept" in tg.set_token("123456789:AAEwrongwrongwrongwrongwrongwrong000")["error"]
    st = tg.set_token(TOKEN)
    assert st["set"] and st["bot"] == "my_jarvis_bot" and st["phones"] == 0 and st["pair_code"] is None
    assert tg.key_path.read_text() == TOKEN and TOKEN not in json.dumps(tg.status())
    reg = build_registry(DEFAULTS)
    out = core.agent.guard.run(reg.get("run_shell"), {"command": "type data\\telegram.key"})
    assert out.startswith("BLOCKED")
    assert not tg.forget()["set"] and not tg.key_path.exists()


def test_only_a_paired_phone_gets_answers(setup):
    core, tg, fake, brain, said = setup
    tg.set_token(TOKEN)
    fake.push(STRANGER, "hello?")
    fake.push(STRANGER, "/pair 000000")  # no code was made
    code = tg.new_pair_code()["pair_code"]
    assert len(code) == 6
    wrong = "000000" if code != "000000" else "111111"
    fake.push(STRANGER, f"/pair {wrong}")
    fake.push(ME, f"/start {code}")
    wait_for(lambda: fake.texts(ME))
    assert fake.texts(STRANGER) == [] and tg.users() == [ME] and tg.status()["phones"] == 1
    assert tg.status()["pair_code"] is None  # used up
    fake.push(STRANGER, f"/pair {code}")
    brain.replies.append(BrainReply("Hello, sir."))
    fake.push(ME, "hello")
    wait_for(lambda: "Hello, sir." in fake.texts(ME))
    time.sleep(0.2)
    assert fake.texts(STRANGER) == []


def test_too_many_wrong_codes_cancel_pairing(setup):
    core, tg, fake, brain, said = setup
    tg.set_token(TOKEN)
    code = tg.new_pair_code()["pair_code"]
    for i in range(T.MAX_PAIR_TRIES):
        tg.handle({"message": {"from": {"id": STRANGER}, "chat": {"id": STRANGER, "type": "private"},
                               "text": f"/pair {(int(code) + i + 1) % 10**6:06d}"}})
    tg.handle({"message": {"from": {"id": STRANGER}, "chat": {"id": STRANGER, "type": "private"}, "text": f"/pair {code}"}})
    assert tg.users() == [] and tg.status()["pair_code"] is None


def test_phone_requests_are_answered_there_not_spoken(setup):
    core, tg, fake, brain, said = setup
    pair(tg, fake)
    brain.replies.append(BrainReply("The PC is fine. " + "x" * 5000))
    fake.push(ME, "how is the PC?")
    wait_for(lambda: len(fake.texts(ME)) >= 3)
    parts = fake.texts(ME)[1:]
    assert parts[0].startswith("The PC is fine.") and len(parts[0]) == T.CHUNK and len("".join(parts)) == 5016
    assert said == []
    assert [m["source"] for m in core.snapshot()["transcript"] if m["role"] == "user"] == ["telegram"]


def test_asks_go_to_the_phone_and_a_yes_there_answers(setup):
    core, tg, fake, brain, said = setup
    pair(tg, fake)
    brain.replies += [BrainReply("", [ToolCall("1", "launch", {"what": "the backup"})]), BrainReply("Backup started.")]
    fake.push(ME, "start the backup")
    wait_for(lambda: any(t.startswith("May I?") for t in fake.texts(ME)))
    assert "May I? Launch the backup\nReply yes or no." in fake.texts(ME)
    assert said == []  # not read out at home
    fake.push(ME, "yes")
    wait_for(lambda: "Backup started." in fake.texts(ME))
    assert "Going ahead." in fake.texts(ME)


def test_stop_new_help_groups_and_non_text(setup):
    core, tg, fake, brain, said = setup
    pair(tg, fake)
    fake.push(ME, "/stop")
    wait_for(lambda: "I'm not doing anything right now." in fake.texts(ME))
    fake.push(ME, "/help")
    wait_for(lambda: any(t.startswith("I'm JARVIS") for t in fake.texts(ME)))
    fake.push(ME, "/new")
    wait_for(lambda: "Fresh start." in fake.texts(ME))
    fake.push(ME, "hi everyone", chat_type="group")
    tg.handle({"update_id": 1, "message": {"from": {"id": ME}, "chat": {"id": ME, "type": "private"}, "photo": [{}]}})
    assert "I can only read text for now." in fake.texts(ME)
    time.sleep(0.2)
    assert "hi everyone" not in json.dumps(core.snapshot()["transcript"])


def test_dashboard_connects_and_pairs(tmp_path: Path, setup):
    core, tg, fake, brain, said = setup
    power = Power({"services": []}, {"root": tmp_path, "data": tmp_path, "home": tmp_path}, tmp_path / "logs")
    d = Dashboard(core, power, voice=None, port=0)
    d.start_in_thread()
    try:
        c = httpx.Client(base_url=d.url, headers={"X-JARVIS-Token": d.token}, timeout=10)
        assert c.get("/api/status").json()["telegram"]["set"] is False
        assert c.post("/api/telegram/pair", json={}).status_code == 400
        assert c.post("/api/telegram", json={"token": "nope"}).status_code == 400
        r = c.post("/api/telegram", json={"token": TOKEN})
        assert r.status_code == 200 and r.json()["bot"] == "my_jarvis_bot" and TOKEN not in r.text
        code = c.post("/api/telegram/pair", json={}).json()["pair_code"]
        assert c.get("/api/status").json()["telegram"]["pair_code"] == code
        assert c.post("/api/telegram", json={"token": ""}).json()["set"] is False
        c.close()
    finally:
        d.stop()
