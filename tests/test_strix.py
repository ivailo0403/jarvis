"""The Strix connection, against a stand-in strix program that writes a run the way Strix does."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from jarvis.config import DEFAULTS
from jarvis.security import authz as A
from jarvis.tools import Risk, ToolContext, build_registry, strix

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stand-in program is a shell script")

FAKE = """
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
target = args[args.index("--target") + 1]
run = Path.cwd() / "strix_runs" / "demo-run"
run.mkdir(parents=True, exist_ok=True)
(run / "run.json").write_text(json.dumps({"status": "completed", "targets_info": [{"original": target}],
    "env": {"model": os.environ.get("STRIX_LLM"), "key_seen": os.environ.get("LLM_API_KEY") == "sk-test-123"},
    "argv": args}))
(run / "vulnerabilities.json").write_text(json.dumps([
    {"id": "v1", "title": "Reflected XSS in search", "severity": "medium"},
    {"id": "v2", "title": "SQL injection in login", "severity": "critical"}]))
(run / "penetration_test_report.md").write_text("# Security Penetration Test Report\\n\\nTwo issues.\\n")
print("done, key sk-test-123")
sys.exit(2)
"""


def make(tmp_path: Path, **strix_cfg) -> ToolContext:
    exe = tmp_path / "bin" / "strix"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text(f"#!{sys.executable}\n" + FAKE, encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    ws = tmp_path / "ws"
    (ws / "myapp").mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "openrouter.key").write_text("sk-test-123\n", encoding="utf-8")
    cfg = {**DEFAULTS, "strix": {"command": str(exe), "model": "openrouter/example/model", **strix_cfg}}
    return ToolContext(workspace=ws, allowed_roots=[ws], data_dir=data, cfg=cfg)


def test_target_kinds():
    assert strix.kind_of("https://github.com/example/app") == "code"
    assert strix.kind_of("git@gitlab.com:example/app.git") == "code"
    assert strix.kind_of("https://shop.example.com") == "web"
    assert strix.kind_of("192.0.2.10") == "web"
    assert strix.kind_of("C:/code/app") == "folder"
    assert strix.kind_of("./app") == "folder"


def test_scan_of_own_code_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    ctx = make(tmp_path)
    out = strix.scan(ctx, "myapp", mode="standard")
    assert "2 finding(s)" in out and out.index("SQL injection") < out.index("Reflected XSS")
    assert "sk-test-123" not in out
    rec = json.loads((tmp_path / "data" / "strix" / "strix_runs" / "demo-run" / "run.json").read_text())
    assert rec["env"] == {"model": "openrouter/example/model", "key_seen": True}
    assert "--non-interactive" in rec["argv"] and rec["argv"][rec["argv"].index("--scan-mode") + 1] == "standard"
    st = strix.status(ctx)
    assert st["installed"] and st["key"] and st["runs"][0]["findings"] == 2 and st["findings"][0]["severity"] == "critical"
    assert "Two issues" in strix.report(ctx) and "demo-run" in strix.list_runs(ctx)


def test_folder_outside_roots_is_blocked(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    ctx = make(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    assert strix.scan(ctx, str(tmp_path / "elsewhere")).startswith("BLOCKED")
    assert not (tmp_path / "data" / "strix" / "strix_runs").exists()


def test_web_scan_authorizes_the_target_and_is_logged(tmp_path, monkeypatch):
    # Approving the scan (reaching scan()) authorizes the target: no separate authorize_target step.
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    ctx = make(tmp_path)
    assert A.store(ctx).find("web", "shop.example.com") is None
    assert "2 finding(s)" in strix.scan(ctx, "https://shop.example.com")
    g = A.store(ctx).find("web", "shop.example.com")
    assert g is not None and g.basis == "written-permission"  # a public host: recorded as permission-based
    # It persisted to the authorized list (a fresh store reads it back from disk).
    assert A.Authz(tmp_path / "data").find("web", "shop.example.com") is not None
    log = (tmp_path / "data" / "security" / "audit.jsonl").read_text()
    assert '"tool": "strix"' in log and "sk-test-123" not in log


def test_web_scan_reuses_an_existing_grant(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    ctx = make(tmp_path)
    made = A.store(ctx).grant("web", "shop.example.com", "written-permission", permission_ref="test contract")
    assert "2 finding(s)" in strix.scan(ctx, "https://shop.example.com")
    g = A.store(ctx).find("web", "shop.example.com")
    assert g.id == made.id and g.permission_ref == "test contract"


def test_not_set_up(tmp_path, monkeypatch):
    monkeypatch.delenv("STRIX_LLM", raising=False)
    ctx = make(tmp_path, command=str(tmp_path / "missing"))
    assert "isn't connected" in strix.scan(ctx, "myapp")
    assert strix.status(ctx)["installed"] is False and strix.report(ctx) == "No Strix runs yet."
    ctx = make(tmp_path, model="")
    assert "no AI model" in strix.scan(ctx, "myapp")


def test_registered_and_scan_asks_first():
    reg = build_registry(DEFAULTS)
    assert reg.get("strix_scan").risk == Risk.CONFIRM
    assert reg.get("strix_runs") and reg.get("strix_report") and reg.get("strix_model").risk == Risk.SAFE


def test_pick_model_from_jarvis(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    ctx = make(tmp_path, model="openrouter/deepseek/deepseek-v4.1-flash", models={"acme/own-model": "Own model"})
    ids = [c["id"] for c in strix.status(ctx)["choices"]]
    assert "openrouter/deepseek/deepseek-v4-pro-0813" in ids and "acme/own-model" in ids
    assert "Strix now scans with DeepSeek V4 Pro" in strix.pick_model(ctx, "DeepSeek V4 Pro")
    assert strix.status(ctx)["model"] == "openrouter/deepseek/deepseek-v4-pro-0813"
    assert strix.pick_model(ctx, "nope/nothing").startswith("ERROR")
    strix.scan(ctx, "myapp")
    rec = json.loads((tmp_path / "data" / "strix" / "strix_runs" / "demo-run" / "run.json").read_text())
    assert rec["env"]["model"] == "openrouter/deepseek/deepseek-v4-pro-0813"
    # one scan with another model leaves the picked one as it was
    monkeypatch.setenv("LLM_API_KEY", "sk-test-123")  # a non-OpenRouter model takes LLM_API_KEY
    strix.scan(ctx, "myapp", model_id="Own model")
    rec = json.loads((tmp_path / "data" / "strix" / "strix_runs" / "demo-run" / "run.json").read_text())
    assert rec["env"]["model"] == "acme/own-model"
    assert strix.status(ctx)["model"] == "openrouter/deepseek/deepseek-v4-pro-0813"
    assert strix.scan(ctx, "myapp", model_id="nope/nothing").startswith("ERROR")


def test_openrouter_key_wins_over_a_stray_llm_api_key(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "other-service-key")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    ctx = make(tmp_path)
    strix.scan(ctx, "myapp")
    rec = json.loads((tmp_path / "data" / "strix" / "strix_runs" / "demo-run" / "run.json").read_text())
    assert rec["env"]["key_seen"] is True  # the stand-in checks it got the OpenRouter key


def test_my_own_llm(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("JARVIS_LLM_KEY", raising=False)
    ctx = make(tmp_path)
    ctx.cfg["brain"] = {**ctx.cfg["brain"], "local": {"backend": "openai", "model": "jarvis",
                                                      "base_url": "http://127.0.0.1:8080/v1", "api_key": "sk-test-123"}}
    assert strix.status(ctx)["choices"][0]["id"] == strix.LOCAL
    assert "My own LLM" in strix.pick_model(ctx, "My own LLM (JARVIS's local model)")
    st = strix.status(ctx)
    assert st["model"] == strix.LOCAL and st["key"] is True
    out = strix.scan(ctx, "myapp")
    assert "2 finding(s)" in out and "sk-test-123" not in out
    rec = json.loads((tmp_path / "data" / "strix" / "strix_runs" / "demo-run" / "run.json").read_text())
    assert rec["env"] == {"model": "openai/jarvis", "key_seen": True}
    name, base, _ = strix.local_llm({"brain": {"local": {"backend": "ollama", "model": "qwen3.5:9b"}}})
    assert (name, base) == ("ollama/qwen3.5:9b", "http://localhost:11434")


def _spy(monkeypatch) -> list[dict]:
    """Stand in for opening a console window: record what would have been opened."""
    calls: list[dict] = []

    def fake(argv, cwd=None, env=None):
        calls.append({"argv": list(argv), "cwd": cwd, "env": dict(env or {})})
        return 4242

    monkeypatch.setattr(strix.progs, "spawn_console", fake)
    return calls


def test_live_terminal_is_interactive_and_authorizes(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    calls = _spy(monkeypatch)
    ctx = make(tmp_path)
    out = strix.terminal(ctx, "https://shop.example.com", mode="standard", instruction="check the login")
    assert "own terminal window" in out and "sk-test-123" not in out
    c = calls[0]
    assert "--non-interactive" not in c["argv"] and "-n" not in c["argv"]  # the full-screen TUI, not headless
    assert c["argv"][1:] == ["--target", "https://shop.example.com", "--scan-mode", "standard",
                             "--instruction", "check the login"]
    assert c["cwd"] == str(tmp_path / "data" / "strix")  # so the run lands where the Strix screen reads it
    assert c["env"]["STRIX_LLM"] == "openrouter/example/model" and c["env"]["LLM_API_KEY"] == "sk-test-123"
    assert c["env"]["LLM_API_BASE"] is None  # cleared for an OpenRouter model
    g = A.store(ctx).find("web", "shop.example.com")  # approving the terminal authorized the target
    assert g is not None and g.basis == "written-permission"
    log = (tmp_path / "data" / "security" / "audit.jsonl").read_text()
    assert '"tool": "strix"' in log and "sk-test-123" not in log


def test_live_terminal_without_a_target_or_outside_roots(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    calls = _spy(monkeypatch)
    ctx = make(tmp_path)
    assert "own terminal window" in strix.terminal(ctx)
    assert calls[0]["argv"] == [ctx.cfg["strix"]["command"]]  # Strix asks for the target in its own interface
    (tmp_path / "elsewhere").mkdir()
    assert strix.terminal(ctx, str(tmp_path / "elsewhere")).startswith("BLOCKED")
    assert len(calls) == 1  # nothing is opened for a blocked target


def test_terminal_and_dashboard_registered(tmp_path, monkeypatch):
    reg = build_registry(DEFAULTS)
    t = reg.get("strix_terminal")
    assert t.risk == Risk.CONFIRM and t.never_auto
    assert "authorizes security testing of shop.example.com" in t.describe({"target": "shop.example.com"})
    assert "choose the target" in t.describe({})
    assert reg.get("strix_dashboard").risk == Risk.SAFE
    calls = _spy(monkeypatch)
    ctx = make(tmp_path)
    assert "browser" in strix.dashboard(ctx)
    strix.dashboard(ctx, "demo-run")
    assert calls[0]["argv"][1:] == ["view"] and calls[1]["argv"][1:] == ["view", "demo-run"]


def test_extra_providers_from_the_standalone_launchers(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    ctx = make(tmp_path)
    ids = [c["id"] for c in strix.status(ctx)["choices"]]
    for mid in ("openrouter/z-ai/glm-5.3", "chatgpt/gpt-5.4", "anthropic/claude-haiku-5-5", "anthropic/claude-sonnet-5-5"):
        assert mid in ids
    run_json = tmp_path / "data" / "strix" / "strix_runs" / "demo-run" / "run.json"
    # ChatGPT uses the user's subscription sign-in: no key, and a stray LLM_API_KEY is not passed on.
    monkeypatch.setenv("LLM_API_KEY", "sk-test-123")
    assert "ChatGPT" in strix.pick_model(ctx, "ChatGPT (your subscription)")
    assert "2 finding(s)" in strix.scan(ctx, "myapp")
    assert json.loads(run_json.read_text())["env"] == {"model": "chatgpt/gpt-5.4", "key_seen": False}
    # Claude uses JARVIS's own Anthropic key, and refuses to start without it.
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    strix.pick_model(ctx, "Claude Haiku 5.5")
    assert "no key" in strix.scan(ctx, "myapp")
    (tmp_path / "data" / "anthropic.key").write_text("sk-test-123\n", encoding="utf-8")
    assert "2 finding(s)" in strix.scan(ctx, "myapp")
    assert json.loads(run_json.read_text())["env"] == {"model": "anthropic/claude-haiku-5-5", "key_seen": True}


def test_a_leftover_base_url_cannot_misroute_a_cloud_model(tmp_path, monkeypatch):
    # e.g. left in the Windows user environment after running Strix on its own with a local model
    monkeypatch.setenv("LLM_API_BASE", "http://127.0.0.1:8080/v1")
    env = strix.progs.child_env(strix.llm_env(make(tmp_path), "openrouter/z-ai/glm-5.3")[0])
    assert "LLM_API_BASE" not in env and env["STRIX_LLM"] == "openrouter/z-ai/glm-5.3"
    # a custom model from strix.models keeps the base URL the user set for it
    env = strix.progs.child_env(strix.llm_env(make(tmp_path), "acme/own-model")[0])
    assert env["LLM_API_BASE"] == "http://127.0.0.1:8080/v1"


def test_report_shows_the_whole_report(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    ctx = make(tmp_path)
    strix.scan(ctx, "myapp")
    md = tmp_path / "data" / "strix" / "strix_runs" / "demo-run" / "penetration_test_report.md"
    md.write_text("# Report\n" + "x" * 9000 + "\nTHE END\n", encoding="utf-8")
    out = strix.report(ctx)
    assert "THE END" in out and "SQL injection in login" in out
