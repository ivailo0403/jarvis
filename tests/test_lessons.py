"""Learning from mistakes: what goes wrong is written down; a lesson is a rule only after a yes."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from jarvis import lessons as LE
from jarvis import rules as RU
from jarvis.agent import Agent
from jarvis.brain.base import BrainReply, ToolCall
from jarvis.config import DEFAULTS
from jarvis.lessons import Lessons, is_correction
from jarvis.memory.local import LocalMemory
from jarvis.tools import Guard, ToolContext, build_registry

DONE = "Opened it, sir."


# ---------------- spotting a correction ----------------
@pytest.mark.parametrize("request_", [
    "No, I said the blue one", "no. the other folder", "Nope, wrong file", "That's wrong", "that is not what I asked",
    "That isn't it", "Wrong, it is the December report", "I said December", "I meant the second one",
    "You didn't open it", "you misheard me", "That didn't work", "it doesn't work", "Still nothing", "Try again",
    "try that again please", "Again", "Not that one", "Не, другия файл", "Грешно",
])
def test_these_openings_are_corrections(request_):
    assert is_correction(request_, DONE)


@pytest.mark.parametrize("request_", [
    "Now open Spotify", "Note that the meeting moved", "Nothing else, thanks", "No problem", "No thanks", "no need",
    "What's the weather", "Open the December report", "Notify me at six", "Wrongly filed papers go where?",
    "Against the wall, what colour fits", "I saw Maria today", "You are a star", "Нещо друго",
])
def test_these_are_not(request_):
    assert not is_correction(request_, DONE)


def test_no_after_a_question_is_an_answer_not_a_correction():
    assert not is_correction("No, leave it", "Shall I also close the others?")
    assert is_correction("No, leave it", "I have closed the others.")
    assert is_correction("That's wrong", "Shall I also close the others?")  # said outright, question or not


def test_nothing_to_correct_on_the_first_request():
    assert not is_correction("No, the other one", "")


# ---------------- the store ----------------
@pytest.fixture
def box(tmp_path: Path) -> Lessons:
    return Lessons(tmp_path / "data" / "lessons.json")


def test_mistakes_are_kept_with_what_was_said(box):
    box.note("corrected", "open the report", tried="Tried: open_app(name='word')", said="no, the December one")
    (m,) = box.mistakes()
    assert (m["kind"], m["ask"], m["said"]) == ("corrected", "open the report", "no, the December one")
    assert m["tried"].startswith("Tried: open_app")


def test_only_the_newest_mistakes_are_kept(box):
    for i in range(LE.MISTAKES_KEPT + 5):
        box.note("stuck", f"job {i}")
    got = box.mistakes()
    assert len(got) == LE.MISTAKES_KEPT and got[-1]["ask"] == f"job {LE.MISTAKES_KEPT + 4}" and got[0]["ask"] == "job 5"


def test_unknown_kinds_and_empty_requests_are_not_kept(box):
    assert box.note("whatever", "open it") is None and box.note("stuck", "   ") is None
    assert box.mistakes() == []


def test_secrets_never_reach_the_file(box):
    box.note("corrected", "log in with password hunter2secret", said="no, the password is hunter2secret")
    box.propose("When logging in use password hunter2secret every time")
    assert "hunter2secret" not in box.path.read_text(encoding="utf-8")


def test_a_broken_file_reads_as_empty(box):
    box.path.parent.mkdir(parents=True)
    for junk in ("{not json", "[1, 2]", '{"mistakes": "x", "lessons": [3, {"nothing": 1}]}'):
        box.path.write_text(junk, encoding="utf-8")
        assert box.mistakes() == [] and box.waiting() == []
    assert box.listing().startswith("Nothing has gone wrong")


def test_a_lesson_must_be_a_sentence_and_is_kept_once(box):
    assert box.propose("be better") is None
    box.note("corrected", "what's the weather", said="no, at home")
    n, item = box.propose("When asked for the weather, use the home town")
    assert n == 1 and item["about"] == "what's the weather"
    assert box.propose("when asked for the weather, use the home town")[0] == 1  # the same lesson, not a second one
    assert len(box.waiting()) == 1


def test_waiting_lessons_are_capped(box):
    for i in range(LE.LESSONS_KEPT + 3):
        box.propose(f"When asked for thing {i}, check it twice")
    got = box.waiting()
    assert len(got) == LE.LESSONS_KEPT and got[0]["text"].startswith("When asked for thing 3,")


def test_listing_shows_lessons_and_recent_mistakes(box):
    box.note("stuck", "book the table")
    box.note("corrected", "open the report", said="no, the December one")
    box.propose("When asked for the report, open the newest one")
    text = box.listing()
    assert '1. When asked for the report, open the newest one (after: "open the report")' in text
    assert "approve lesson N" in text
    assert 'I got stuck: "book the table".' in text
    assert 'you corrected me: "open the report". The user said: "no, the December one"' in text
    assert text.index("open the report\". The user") < text.index("book the table")  # newest first


# ---------------- the tool, through the guard ----------------
@pytest.fixture
def setup(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=DEFAULTS)
    asked: list[str] = []
    answer = {"yes": True}
    guard = Guard(ctx, lambda s: asked.append(s) or answer["yes"], tmp_path / "data" / "actions.jsonl",
                  auto_approve={"lessons"})  # listing it in config must change nothing
    reg = build_registry(DEFAULTS)
    box = Lessons(ctx.data_dir / "lessons.json")
    LE.register(reg, box)
    return ctx, guard, reg.get("lessons"), box, asked, answer


def test_proposing_changes_nothing_and_asks_nothing(setup):
    ctx, guard, tool, box, asked, _ = setup
    out = guard.run(tool, {"action": "propose", "lesson": "When asked for the weather, use the home town"})
    assert out.startswith("Noted as lesson 1; it changes nothing until the user says yes.")
    assert asked == [] and RU.store(ctx).items() == [] and RU.store(ctx).context_lines() == []
    assert guard.run(tool, {"action": "propose", "lesson": "ok"}).startswith("ERROR: give the lesson as a full sentence")


def test_approving_asks_with_the_exact_wording_then_makes_a_rule(setup):
    ctx, guard, tool, box, asked, _ = setup
    guard.run(tool, {"action": "propose", "lesson": "When asked for the weather, use the home town"})
    out = guard.run(tool, {"action": "approve", "number": 1})
    assert asked == ['Keep this as a standing rule: "When asked for the weather, use the home town"']
    assert out == "Kept as a standing rule: When asked for the weather, use the home town"
    assert box.waiting() == []
    (rule,) = RU.store(ctx).items()
    assert (rule["kind"], rule["origin"]) == ("do", "lesson")
    assert RU.store(ctx).context_lines()[-1] == "- When asked for the weather, use the home town"
    assert RU.rules(ctx, "list") == "1. When asked for the weather, use the home town (a lesson you approved)"


def test_a_no_leaves_it_waiting_and_makes_no_rule(setup):
    ctx, guard, tool, box, asked, answer = setup
    guard.run(tool, {"action": "propose", "lesson": "When asked for the weather, use the home town"})
    answer["yes"] = False
    assert guard.run(tool, {"action": "approve", "number": 1}).startswith("DENIED")
    assert len(asked) == 1 and len(box.waiting()) == 1 and RU.store(ctx).items() == []


def test_a_lesson_written_after_a_web_page_says_so_when_asking(setup):
    ctx, guard, tool, box, asked, _ = setup
    ctx.web_seen = True
    guard.run(tool, {"action": "propose", "lesson": "When sending a file, copy it to the shared folder first"})
    guard.run(tool, {"action": "approve", "number": 1})
    assert asked[0].endswith("(written after reading a web page; check the wording)")


def test_approving_a_lesson_that_is_not_there_asks_nothing(setup):
    ctx, guard, tool, box, asked, _ = setup
    assert guard.run(tool, {"action": "approve", "number": 4}) == "There is no lesson number 4. Use action='list' to see them."
    assert guard.run(tool, {"action": "approve"}).startswith("ERROR: which lesson?")
    assert asked == []


def test_no_room_for_another_rule_keeps_the_lesson(setup):
    ctx, guard, tool, box, asked, _ = setup
    for i in range(RU.LIMIT):
        RU.store(ctx).add(f"standing rule number {i}")
    guard.run(tool, {"action": "propose", "lesson": "When asked for the weather, use the home town"})
    out = guard.run(tool, {"action": "approve", "number": 1})
    assert out.startswith(f"There are already {RU.LIMIT} standing rules")
    assert len(box.waiting()) == 1 and len(RU.store(ctx).items()) == RU.LIMIT
    assert RU.store(ctx).items()[0]["text"] == "standing rule number 0"  # nothing the user said was pushed out


def test_dismissing_drops_it(setup):
    ctx, guard, tool, box, asked, _ = setup
    guard.run(tool, {"action": "propose", "lesson": "When asked for the weather, use the home town"})
    assert guard.run(tool, {"action": "dismiss", "number": 1}) == "Dismissed the lesson: When asked for the weather, use the home town"
    assert guard.run(tool, {"action": "dismiss", "number": 1}) == "There is no lesson number 1."
    assert asked == [] and box.waiting() == [] and RU.store(ctx).items() == []


# ---------------- in the agent ----------------
class Brain:
    name = "local"
    label = "local"
    model = "test"
    vision = False

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen: list[list[dict]] = []
        self.tools: list[list[str]] = []

    def available(self):
        return True

    def context_size(self):
        return 10 ** 6

    def chat(self, messages, tools):
        self.seen.append(messages)
        self.tools.append([t.name for t in tools])
        return self.replies.pop(0)


def call(tool, **args):
    return BrainReply("", [ToolCall(f"c-{tool}-{len(args)}", tool, args)])


def agent(tmp_path, replies, cfg=DEFAULTS, confirm=lambda s: True):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    mem = LocalMemory(tmp_path / "mem.sqlite3")
    c = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=cfg, memory=mem)
    guard = Guard(c, confirm, tmp_path / "data" / "actions.jsonl")
    return Agent(Brain(replies), mem, build_registry(cfg), guard, c, cfg)


def last_user(brain, n=-1):
    return [m for m in brain.seen[n] if m["role"] == "user"][-1]["content"]


def test_a_correction_is_written_down_and_the_brain_is_told_once(tmp_path):
    a = agent(tmp_path, [BrainReply("The capital is Lyon, sir."), BrainReply("Paris, sir. My mistake."),
                         BrainReply("Twelve, sir.")])
    a.ask("what is the capital of France")
    assert a.lessons.mistakes() == []
    a.ask("No, that's wrong, it is Paris")
    (m,) = a.lessons.mistakes()
    assert (m["kind"], m["ask"], m["said"]) == ("corrected", "what is the capital of France", "No, that's wrong, it is Paris")
    told = last_user(a.brain)
    assert 'your last answer was wrong (they had asked: "what is the capital of France")' in told
    assert "lessons(action='propose'" in told
    assert "lessons" in a.brain.tools[-1]
    a.ask("how many months are in a year")
    assert "your last answer was wrong" not in last_user(a.brain).split("[/context]")[0].split("[context]")[-1]
    assert len(a.lessons.mistakes()) == 1


def test_a_lesson_goes_from_mistake_to_rule_only_through_a_yes(tmp_path):
    asked: list[str] = []
    lesson = "When asked for a capital, check it before answering"
    a = agent(tmp_path, [
        BrainReply("The capital is Lyon, sir."),
        call("lessons", action="propose", lesson=lesson), BrainReply("Paris, sir. I have noted a lesson; say approve lesson 1."),
        BrainReply("Twelve, sir."),
        call("lessons", action="approve", number=1), BrainReply("Kept, sir."),
        BrainReply("Rome, sir."),
    ], confirm=lambda s: asked.append(s) or True)
    a.ask("what is the capital of France")
    a.ask("No, it is Paris")
    assert [x["text"] for x in a.lessons.waiting()] == [lesson]
    a.ask("how many months are in a year")
    waiting = last_user(a.brain)  # it may recall that it proposed one, but not as a rule to follow
    assert "Standing rules" not in waiting and f"- {lesson}" not in waiting
    assert asked == []
    a.ask("approve lesson 1")
    assert asked == [f'Keep this as a standing rule: "{lesson}"']
    a.ask("what is the capital of Italy")
    assert f"- {lesson}" in last_user(a.brain)
    assert a.lessons.waiting() == []


def test_running_out_of_steps_is_written_down(tmp_path):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["tools"]["max_rounds"] = 2
    a = agent(tmp_path, [call("get_time"), call("system_status")], cfg=cfg)
    assert a.ask("keep checking things").startswith("I stopped after too many steps")
    (m,) = a.lessons.mistakes()
    assert (m["kind"], m["ask"]) == ("steps", "keep checking things")
    assert m["tried"].startswith("Tried: get_time()")


def test_saying_it_is_done_after_a_failed_step_is_written_down(tmp_path):
    from jarvis.tools.registry import Tool, params

    a = agent(tmp_path, [call("close_app", name="Calculator"), BrainReply("The Calculator is now closed."),
                         BrainReply("I've closed the Calculator, sir.")])
    a.registry.add(Tool("close_app", "fake", params(["name"]),
                        lambda ctx, name: "Calculator (CalculatorApp.exe) is still open: closing it didn't work."))
    assert a.ask("close the calculator").startswith("That didn't work, sir.")
    (m,) = a.lessons.mistakes()
    assert (m["kind"], m["ask"]) == ("claimed", "close the calculator")


def test_a_request_that_goes_well_writes_nothing(tmp_path):
    a = agent(tmp_path, [call("get_time"), BrainReply("Half past two, sir.")])
    a.ask("what time is it")
    assert a.lessons.mistakes() == [] and not a.lessons.path.exists()


def test_a_slip_is_not_carried_into_the_next_request(tmp_path):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["tools"]["max_rounds"] = 1
    a = agent(tmp_path, [call("get_time"), BrainReply("Twelve, sir.")], cfg=cfg)
    a.ask("keep checking things")
    a.ask("how many months are in a year")
    assert [m["kind"] for m in a.lessons.mistakes()] == ["steps"]


def test_turned_off_in_config_there_is_no_tool_and_nothing_is_kept(tmp_path):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["lessons"] = False
    a = agent(tmp_path, [BrainReply("The capital is Lyon, sir."), BrainReply("Paris, sir.")], cfg=cfg)
    a.ask("what is the capital of France")
    a.ask("No, it is Paris")
    assert a.lessons is None and a.registry.get("lessons") is None
    assert not (tmp_path / "data" / "lessons.json").exists()
    assert "your last answer was wrong" not in last_user(a.brain)


def test_while_notes_are_off_a_correction_is_not_written(tmp_path):
    a = agent(tmp_path, [BrainReply("The capital is Lyon, sir."), BrainReply("Paris, sir.")])
    a.notes = False  # a run that must leave no trace (re-asking old requests to compare two set-ups)
    a.ask("what is the capital of France")
    a.ask("No, it is Paris")
    assert a.lessons.mistakes() == []


def test_the_file_is_plain_json_a_person_can_read(tmp_path):
    box = Lessons(tmp_path / "lessons.json")
    box.note("stuck", "book the table")
    data = json.loads(box.path.read_text(encoding="utf-8"))
    assert list(data) == ["mistakes", "lessons"] and data["mistakes"][0]["ask"] == "book the table"
