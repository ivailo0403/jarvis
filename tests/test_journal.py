"""Diary, saved skills and hiding secrets before anything is written down."""

from __future__ import annotations

import datetime as dt
import json

import pytest

from jarvis.agent import Agent
from jarvis.brain.base import BrainReply, ToolCall
from jarvis.config import DEFAULTS
from jarvis.journal import Diary, Skills, worked_steps
from jarvis.redact import redact
from tests.test_core import FakeBrain, env, run  # noqa: F401  (fixture)


@pytest.mark.parametrize("text,hidden", [
    ("my password is hunter2!", "hunter2"),
    ("password: abc123", "abc123"),
    ("PIN 4821", "4821"),
    ("the code is 482913", "482913"),
    ("key sk-ant-api03-abcdefghijklmnopqrstuv", "sk-ant"),
    ("card 4111 1111 1111 1111 exp", "4111"),
    ("IBAN BG80BNBG96611020345678 ok", "BG80"),
    ("EGN 0141010011 here", "0141010011"),
    ("Authorization: Bearer abcdefghijklmnop1234", "abcdefghijklmnop1234"),
    ("парола: тайна123", "тайна123"),
    ("token: ghp_aaaaaaaaaaaaaaaaaaaaaaaaaaaa", "ghp_"),
])
def test_secrets_are_hidden(text, hidden):
    out = redact(text)
    assert hidden not in out and "[hidden]" in out


@pytest.mark.parametrize("text", [
    "open the password manager", "pin the tab", "use code BLACKFRIDAY", "call 0888123456", "ts 1797460023",
    "Get-Process | Where MainWindowTitle", "card 4111 1111 1111 1112",  # fails the card check
])
def test_ordinary_text_is_kept(text):
    assert redact(text) == text


def test_action_log_hides_what_was_typed(env):
    run(env, "write_file", path="note.txt", content="wifi password: Sunflower77")
    row = json.loads(env["guard"].log_path.read_text().splitlines()[-1])
    assert "Sunflower77" not in json.dumps(row) and "[hidden]" in row["args"]["content"]


def test_steps_that_did_something_are_kept_in_order():
    msgs = [
        {"role": "assistant", "content": "", "tool_calls": [ToolCall("1", "browser_open", {"url": "https://example.com"})]},
        {"role": "tool", "tool_call_id": "1", "content": "Page..."},
        {"role": "assistant", "content": "", "tool_calls": [ToolCall("2", "browser_click", {"number": 4})]},
        {"role": "tool", "tool_call_id": "2", "content": "Nothing on the page changed."},
        {"role": "assistant", "content": "", "tool_calls": [ToolCall("3", "browser_keys", {"key": "ArrowDown"}),
                                                            ToolCall("4", "browser_keys", {"key": "ArrowDown"})]},
        {"role": "tool", "tool_call_id": "3", "content": "ok"}, {"role": "tool", "tool_call_id": "4", "content": "ok"},
    ]
    assert worked_steps(msgs) == ["browser_open(url='https://example.com')", "browser_keys(key='ArrowDown') x2"]


def test_diary_writes_a_day_and_reads_it_back(tmp_path):
    d = Diary(tmp_path / "diary")
    when = dt.datetime(2026, 12, 17, 1, 30)
    d.add("log in with password: Secret9", "Logged in, sir.", ["browser_open(url='https://x.y')"], "Claude Haiku 5.5", 4.2, when)
    d.add("what time is it", "It is 01:31.", [], "local", 0.8, when.replace(minute=31))
    text = (tmp_path / "diary" / "2026-12-17.md").read_text()
    assert text.startswith("# JARVIS diary, Thursday 17 December 2026")
    assert "## 01:30 log in with password: [hidden]" in text and "Secret9" not in text
    assert "- Answer (Claude Haiku 5.5, 4 s): Logged in, sir." in text and "## 01:31 what time is it" in text
    assert d.read("2026-12-17") == text
    assert "No diary for 2026-12-18" in d.read("2026-12-18") and "2026-12-17" in d.read("2026-12-18")
    assert "YYYY-MM-DD" in d.read("next tuesday")


def test_skills_are_learned_updated_and_found(tmp_path):
    s = Skills(tmp_path / "skills.json")
    assert s.learn("what time is it", ["system_info()"]) is None  # one step: nothing to learn
    long = ["browser_open(url='https://www.nytimes.com/games/wordle')", "browser_click(number=3)", "play_wordle()"]
    s.learn("play wordle for me", long, "local")
    s.learn("please play the wordle", ["browser_open(url='https://www.nytimes.com/games/wordle')", "play_wordle()"], "claude")
    assert len(s.items) == 1 and s.items[0]["ok"] == 2 and len(s.items[0]["steps"]) == 2  # shorter method kept
    s.learn("convert my holiday video to mp4", ["list_dir(path='Videos')", "video_convert(path='a.mov')"])
    assert [k["ask"] for k in s.find("can you play wordle")] == ["play wordle for me"]
    assert s.find("open notepad") == []
    again = Skills(tmp_path / "skills.json")  # kept on disk
    assert len(again.items) == 2 and "1. 'convert my holiday video to mp4'" in again.listing()
    assert again.forget(2).startswith("Forgot the skill for 'play wordle") and len(again.items) == 1
    assert "no skill number 9" in again.forget(9)


def test_agent_keeps_a_diary_and_reuses_what_worked(env):
    from jarvis.tools.registry import Tool, params

    env["reg"].add(Tool("browser_open", "fake", params(["url"]), lambda ctx, url: "Wordle page"))
    env["reg"].add(Tool("play_wordle", "fake", params([]), lambda ctx: "Solved in 4."))
    brain = FakeBrain([BrainReply("", [ToolCall("1", "browser_open", {"url": "https://www.nytimes.com/games/wordle"})]),
                       BrainReply("", [ToolCall("2", "play_wordle", {})]), BrainReply("Solved it in four, sir."),
                       BrainReply("", [ToolCall("3", "play_wordle", {})]), BrainReply("Again: solved in four.")])
    agent = Agent(brain, env["mem"], env["reg"], env["guard"], env["ctx"], DEFAULTS)
    assert agent.ask("play wordle") == "Solved it in four, sir."
    diary = agent.diary.read("today")
    assert "play wordle" in diary and "play_wordle()" in diary and "Solved it in four" in diary
    assert agent.skills.items[0]["steps"] == ["browser_open(url='https://www.nytimes.com/games/wordle')", "play_wordle()"]
    agent.ask("play today's wordle")
    hint = brain.seen[-2][-1]["content"]  # the question as the brain first saw it
    assert "Methods that worked before" in hint and "play_wordle()" in hint
    assert "read_diary" in env["reg"].tools and "skills" in env["reg"].tools


def test_a_stuck_request_is_not_saved_as_a_skill(env):
    from jarvis.tools.registry import Tool, params

    env["reg"].add(Tool("browser_click", "fake", params([]), lambda ctx, number: "Nothing on the page changed."))
    brain = FakeBrain([BrainReply("", [ToolCall(str(i), "browser_click", {"number": 7})]) for i in range(10)])
    agent = Agent(brain, env["mem"], env["reg"], env["guard"], env["ctx"], DEFAULTS)
    assert agent.ask("click it twice").startswith("I got stuck")
    assert agent.skills.items == [] and "I got stuck" in agent.diary.read("today")
