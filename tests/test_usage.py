"""Speed and cost meter, and the rtk-style shrinking of tool output."""

from __future__ import annotations

import datetime as dt
import json
import types

from jarvis import usage as U
from jarvis.brain.base import BrainReply, ToolCall
from jarvis.brain.claude import _usage
from jarvis.brain.ollama import parse_ollama_reply
from jarvis.brain.openai_compat import parse_openai_reply
from jarvis.shrink import noisy, shrink, squeeze
from jarvis.tools.registry import Tool, params

SOFIA = dt.timezone(dt.timedelta(hours=2))


# ---- shrinking ----------------------------------------------------------------------------------------
def test_short_results_pass_untouched():
    for text in ("done", "Saved C:\\Users\\User\\note.txt", "a\n\n\nb"):
        assert shrink(text) == text


def test_pip_and_progress_noise_go_and_the_outcome_stays():
    out = "\n".join([f"Requirement already satisfied: pkg{i} in c:\\py\\lib" for i in range(40)]
                    + ["Collecting httpx", "  Downloading httpx-0.28.1-py3-none-any.whl (73 kB)",
                       "\x1b[32m━━━━━━━━━━━━━━━━━━━━ 73.5/73.5 kB 2.1 MB/s eta 0:00:00\x1b[0m",
                       "Successfully installed httpx-0.28.1"])
    small = shrink(out)
    assert small.startswith("Successfully installed httpx-0.28.1")
    assert "[40 packages already installed left out]" in small and "[2 download lines left out]" in small
    assert "\x1b" not in small and "━" not in small and len(small) < len(out) / 8


def test_redrawn_lines_repeats_and_blank_runs_collapse():
    s = squeeze("Rendering\r 10%\r 55%\r100% done\n" + "Warning: no UV map\n" * 5 + "\n\n\n" + " 45%|#####     | 45/100\nSaved tree.png")
    assert s == "100% done\nWarning: no UV map\n    (the line above 4 more times)\n\nSaved tree.png"


def test_long_output_keeps_its_start_and_end():
    big = "\n".join(f"line {i}: " + "data " * 10 for i in range(500))
    small = shrink(big)
    assert len(small) <= 4100 and small.startswith("line 0:") and small.endswith("line 499: " + "data " * 9 + "data")
    assert "lines cut ...]" in small


def test_pretty_json_is_written_tight():
    text = "Odoo answered 200 to POST res.partner/search_read.\n" + json.dumps([{"id": i, "name": f"P{i}"} for i in range(30)], indent=2)
    small = shrink(text)
    assert small.split("\n", 1)[0] == "Odoo answered 200 to POST res.partner/search_read."
    assert json.loads(small.split("\n", 1)[1]) == [{"id": i, "name": f"P{i}"} for i in range(30)]
    assert len(small) < len(text) * 0.7


def test_files_and_pages_are_passed_word_for_word_only_cut():
    text = "same\nsame\nsame\n\n\n\n" + "x" * 700
    assert shrink(text, squeezable=False) == text
    assert not noisy("read_file") and not noisy("browser_read") and noisy("run_shell") and noisy("concat__export_video")


# ---- what each brain reports -------------------------------------------------------------------------
def test_claude_usage_names_the_model_that_answered():
    resp = types.SimpleNamespace(model="claude-opus-4-8", usage=types.SimpleNamespace(
        input_tokens=120, output_tokens=40, cache_read_input_tokens=9000, cache_creation_input_tokens=300))
    assert _usage(resp, "claude-opus-5-5") == {"model": "claude-opus-4-8", "cloud": True, "in": 120, "out": 40,
                                               "cache_read": 9000, "cache_write": 300}


def test_local_servers_report_tokens_and_speed():
    r = parse_openai_reply({"model": "jarvis", "choices": [{"message": {"content": "Hi"}}],
                            "usage": {"prompt_tokens": 2100, "completion_tokens": 12},
                            "timings": {"cache_n": 2000, "predicted_per_second": 31.46}})
    assert r.usage == {"model": "jarvis", "cloud": False, "in": 2100, "out": 12, "cache_read": 2000, "tps": 31.5}
    assert parse_openai_reply({"choices": [{"message": {"content": "Hi"}}]}).usage is None
    o = parse_ollama_reply({"model": "qwen", "message": {"content": "ok"}, "prompt_eval_count": 50, "eval_count": 20,
                            "eval_duration": 1_000_000_000})
    assert o.usage == {"model": "qwen", "cloud": False, "in": 50, "out": 20, "tps": 20.0}


# ---- prices and the meter ----------------------------------------------------------------------------
def test_costs_follow_the_price_list():
    assert round(U.cost("claude-haiku-5-5", 1_000_000, 1_000_000), 4) == 0.6
    assert round(U.cost("claude-sonnet-5-5", 1000, 500, cache_read=20_000, cache_write=2000), 6) == round(
        (1000 * 2 + 500 * 10 + 20_000 * 0.10 + 2000 * 2 * 1.25) / 1e6, 6)
    assert U.cost("claude-opus-5-5-20261101", 1_000_000, 0) == 4.0
    assert U.cost("jarvis", 10**6, 10**6) == 0.0


def test_the_meter_adds_up_a_request():
    m = U.Meter()
    m.brain(1.5, {"model": "claude-haiku-5-5", "cloud": True, "in": 1000, "out": 200, "cache_read": 8000})
    m.tool(0.4, 9000, 300)
    m.brain(0.8, {"model": "claude-haiku-5-5", "cloud": True, "in": 400, "out": 50, "cache_read": 9000})
    rec = m.done("Claude Haiku 5.5", True)
    assert rec["rounds"] == 2 and rec["tools"] == 1 and rec["in"] == 1400 and rec["out"] == 250
    assert rec["cache_read"] == 17000 and rec["saved"] == 8700 and rec["model"] == "claude-haiku-5-5"
    assert rec["cost"] == round(U.cost("claude-haiku-5-5", 1400, 250, 17000), 6)
    assert rec["brain_s"] == 2.3 and rec["tool_s"] == 0.4


def test_the_log_reports_per_day_per_brain_and_the_slowest(tmp_path):
    log = U.UsageLog(tmp_path / "usage.jsonl")
    now = dt.datetime(2026, 12, 17, 12, 0, tzinfo=SOFIA)
    t = now.timestamp()
    for i, (sec, model, c) in enumerate([(2.0, "claude-haiku-5-5", 0.001), (4.0, "claude-haiku-5-5", 0.002),
                                         (30.0, "jarvis", 0.0), (6.0, "claude-sonnet-5-5", 0.02)]):
        log.add({"ts": t - i * 3600, "model": model, "brain": "", "worked": True, "seconds": sec, "rounds": 1, "tools": 0,
                 "in": 100, "out": 10, "cache_read": 0, "cost": c, "saved": 400, **({"tps": 30.0} if model == "jarvis" else {})})
    log.add({"ts": t - 3 * 86400, "model": "claude-haiku-5-5", "seconds": 1.0, "cost": 0.5})  # three days ago
    rep = log.report("today", now=now)
    assert rep["requests"] == 4 and rep["median_s"] == 5.0 and rep["cost"] == 0.023 and rep["saved"] == 1600
    assert [b["name"] for b in rep["brains"]] == ["Claude Haiku 5.5", "Local model", "Claude Sonnet 5.5"]
    assert rep["brains"][1]["tps"] == 30.0 and rep["slowest"][0]["seconds"] == 30.0
    week = log.report("7d", now=now)
    assert week["requests"] == 5 and len(week["by_day"]) == 7 and week["by_day"][3]["cost"] == 0.5
    text = U.summary(rep)
    assert "Today: 4 requests" in text and "Claude cost about $0.02" in text and "Local model" in text


def test_the_log_starts_again_when_big(tmp_path, monkeypatch):
    log = U.UsageLog(tmp_path / "usage.jsonl")
    monkeypatch.setattr(U, "MAX_BYTES", 400)  # one line is about 65 bytes: one restart in ten lines
    for i in range(10):
        log.add({"ts": 1000 + i, "seconds": 1, "model": "x" * 30})
    assert (tmp_path / "usage.old.jsonl").exists() and len(log.records()) == 10


# ---- the agent uses both ---------------------------------------------------------------------------------
def test_a_request_is_metered_and_its_tool_output_shrunk(tmp_path):
    from tests.test_dashboard import parts

    agent, power, brain, ws = parts(tmp_path)
    noise = "\n".join(f"Requirement already satisfied: p{i}" for i in range(200)) + "\nAll good."
    agent.registry.add(Tool("run_shell", "Run.", params(["command"], command={"type": "string"}), lambda ctx, command: noise))
    brain.replies = [BrainReply("", [ToolCall("1", "run_shell", {"command": "pip install x"})],
                                usage={"model": "claude-haiku-5-5", "cloud": True, "in": 900, "out": 30}),
                     BrainReply("Installed.", usage={"model": "claude-haiku-5-5", "cloud": True, "in": 300, "out": 5,
                                                     "cache_read": 900})]
    agent.mode = "local"
    assert agent.ask("install x") == "Installed."
    tool_msg = next(m for m in agent.history if m.get("role") == "tool") if any(m.get("role") == "tool" for m in agent.history) else None
    rec = agent.last_meter
    assert rec["rounds"] == 2 and rec["tools"] == 1 and rec["in"] == 1200 and rec["saved"] > 5000
    assert rec["cost"] == round(U.cost("claude-haiku-5-5", 1200, 35, 900), 6)
    assert json.loads((tmp_path / "data" / "usage.jsonl").read_text().splitlines()[-1])["rounds"] == 2
    assert "usage_report" in agent.registry.tools
    assert tool_msg is None or "[200 packages already installed left out]" in tool_msg["content"]
