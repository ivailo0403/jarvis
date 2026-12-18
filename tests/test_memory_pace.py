"""Memory learns (commits) only in quiet moments, never while JARVIS answers a question."""

from __future__ import annotations

import time
from types import SimpleNamespace

from jarvis.config import DEFAULTS
from jarvis.dashboard.core import Core


class Memory:
    name = "openviking"

    def __init__(self):
        self.auto_commit = True
        self.lines = 0
        self.commits = 0

    def record(self, role, text):
        self.lines += 1

    def due(self):
        return self.lines >= 2

    def commit(self):
        self.commits += 1
        self.lines = 0

    def settle(self, timeout):
        self.settled = getattr(self, "settled", 0) + 1

    def close(self):
        pass


class Agent:
    def __init__(self, memory):
        self.memory = memory
        self.guard = SimpleNamespace(confirm=None)
        self.ctx = SimpleNamespace(stopped=None, memory=memory)
        self.registry = SimpleNamespace(get=lambda name: None)
        self.on_tool = None
        self.answered_by = "local"
        self.last_meter = None
        self.mode = "auto"
        self.warmed = 0

    def warm_up(self):
        self.warmed += 1

    def ask(self, text, use_cloud=False, image=None):
        self.memory.record("user", text)
        time.sleep(0.3)  # answering
        self.memory.record("assistant", "ok")
        return "ok"


def core_with(memory, quiet=0.2):
    cfg = {**DEFAULTS, "memory": {"learn_after_idle": quiet, "learn_check": 0.05}, "voice": {"tts": {"enabled": False}}}
    return Core(Agent(memory), cfg)


def wait_for(fn, seconds=3.0):
    end = time.time() + seconds
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.02)
    return False


def test_the_dashboard_takes_over_when_memory_learns():
    mem = Memory()
    core = core_with(mem)
    try:
        assert mem.auto_commit is False
    finally:
        core.close()


def test_memory_learns_once_jarvis_has_been_quiet_a_while():
    mem = Memory()
    core = core_with(mem, quiet=0.3)
    try:
        commits_during = []
        orig = core.agent.ask

        def ask(text, use_cloud=False, image=None):
            out = orig(text, use_cloud, image)
            commits_during.append(mem.commits)
            return out

        core.agent.ask = ask
        core.chat("hello")
        assert commits_during == [0]  # nothing was learned while the question was answered
        assert mem.commits == 0  # and not right after it either
        assert wait_for(lambda: mem.commits == 1)
        time.sleep(0.3)
        assert mem.commits == 1  # once is enough until more is said
    finally:
        core.close()


def test_nothing_is_learned_while_busy():
    mem = Memory()
    mem.lines = 5
    core = core_with(mem, quiet=0.0)
    try:
        core._chat_lock.acquire()  # a question is being answered
        time.sleep(0.4)
        assert mem.commits == 0
        core._chat_lock.release()
        assert wait_for(lambda: mem.commits == 1)
    finally:
        core.close()


def test_after_learning_the_local_brain_is_warmed_again():
    mem = Memory()
    mem.lines = 5
    core = core_with(mem, quiet=0.0)
    try:
        assert wait_for(lambda: mem.commits == 1)
        assert wait_for(lambda: core.agent.warmed == 1)  # its instructions and tools, read again
        assert getattr(mem, "settled", 0) >= 1  # only after the memory server had finished
        time.sleep(0.3)
        assert core.agent.warmed == 1
    finally:
        core.close()


def test_no_warm_up_when_claude_answers():
    mem = Memory()
    mem.lines = 5
    core = core_with(mem, quiet=0.0)
    core.agent.mode = "claude"
    try:
        assert wait_for(lambda: mem.commits == 1)
        time.sleep(0.3)
        assert core.agent.warmed == 0
    finally:
        core.close()


def test_a_late_plug_in_gets_the_local_brain_warmed_again_once():
    mem = Memory()
    core = core_with(mem, quiet=0.0)
    agent = core.agent
    agent.warm_sig = "v1"
    agent.prefix_sig = lambda: agent.sig_now
    agent.sig_now = "v1"
    try:
        time.sleep(0.3)
        assert agent.warmed == 0  # nothing changed
        agent.sig_now = "v2"  # Windows-MCP joined: one more line in the instructions
        assert wait_for(lambda: agent.warmed == 1)
        time.sleep(0.3)
        assert agent.warmed == 1  # once, even though this stand-in warm-up doesn't record it
    finally:
        core.close()
