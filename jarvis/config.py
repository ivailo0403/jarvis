"""Load config.yaml (next to the project, or the path in JARVIS_CONFIG)."""

from __future__ import annotations

import copy
import os
from pathlib import Path

import yaml

PROJECT_DIR = Path(__file__).resolve().parent.parent

DEFAULTS: dict = {
    "user": {"name": "Sir"},
    "assistant": {"name": "JARVIS"},
    "briefing": {"location": ""},
    # Jarvis Eye, the live 3D globe (tools/eye.py). folder: the jarvis-eye checkout (empty = ../jarvis-eye when it
    # is there); node: Node 24's node.exe (empty = a node-v24* folder next to it, or PATH); history: record Bulgaria's
    # flights, buses, quakes and fires (7 days) for questions like "what landed in Sofia this morning?".
    "eye": {"folder": "", "node": "", "url": "http://localhost:4173", "history": True},
    # Folders search_documents reads (tools/documents.py); the index stays in data/documents.sqlite3.
    "documents": {"folders": ["~/Documents", "~/Desktop"], "refresh_minutes": 60, "start_delay": 120},
    "brain": {
        "local": {"backend": "ollama", "model": "qwen3.5:9b", "host": "http://localhost:11434",
                  "base_url": "http://127.0.0.1:8080/v1", "think": False,
                  "options": {"num_ctx": 16384, "temperature": 0.4}},
        "mode": "local",  # local | auto | claude (the dashboard's Brain switch saves its own choice)
        "cloud": {"model": "claude-opus-5-5", "max_tokens": 16000, "effort": "medium"},
        # More cloud models through one OpenRouter key (brain/openrouter.py). effort "" = each model's own;
        # tool_tokens: how much of a request may be tool descriptions; models: {"maker/model-id": "Name"} adds choices.
        "openrouter": {"enabled": True, "model": "deepseek/deepseek-v4.1-flash", "max_tokens": 16000, "effort": "",
                       "tool_tokens": 24000, "provider": {}, "models": {}},
    },
    "memory": {"backend": "openviking", "url": "http://127.0.0.1:1933", "commit_every": 20, "recall_limit": 5},
    "paths": {"data": "data", "workspace": "~/Documents/JARVIS"},
    "files": {"allowed_roots": ["~/Documents", "~/Desktop", "~/Downloads"]},
    # Everyday actions run without asking. The few that always ask are listed in tools/guard.py.
    "tools": {"enabled": ["files", "apps", "shell", "control", "system", "browser", "cad", "video", "reminders", "briefing", "rules", "planner", "documents", "store"], "max_rounds": 30,
              "auto_approve": ["open_app", "close_app", "type_text", "press_keys", "mouse_click", "list_dir",
                               "read_file", "search_files", "write_file", "make_dir", "move_path"],
              # Who decides where the guard would ask or refuse (tools/guard.py): rules | model_asks | model.
              # safety_brain: auto (the cloud brain when the mode uses one and it is connected) | local.
              "safety": "rules", "safety_brain": "auto"},
    "browser": {"channel": "chrome", "headless": False},  # channel: chrome | msedge
    # The ethical-hacking lab (jarvis/tools/security.py). Its tools show on the dashboard but
    # refuse to run until the Kali VM is set up (scripts/security_lab) and security.vm.host is
    # filled in. Every scan is gated by the authorization gate and logged (data/security/).
    # Defense screen and alerts (tools/defense.py): who is knocking on this PC. ip_lookup sends internet addresses
    # (never local ones) to ipinfo.io for country/ISP; alert: the lowest level that pings you (low|medium|high).
    "defense": {"watch": True, "alert": "medium", "hours": 24, "ip_lookup": True, "ipinfo_token": "", "firewall_log": "",
                "lookups_per_refresh": 25, "offsite_folder": "auto", "hunt_minutes": 10,
                "hunt_min_level": "medium", "hunt_ignore": ["(Sysmon Alert)"], "guard": "auto",
                "maltrail_logs": "", "suricata_eve": "", "suricata_ssh": "", "suricata_key": "data/security/sensor_id_ed25519"},
    # strict_after_web: once a web page, email or plug-in output was read, every shell command, keystroke and
    # click asks (tools/guard.py). Off: only uploads, script files and writes outside your folders ask then.
    "security": {"strict_after_web": False, "vm": {"host": "", "port": 22, "user": "jarvis",
                        "key": "data/security/kali_id_ed25519",
                        "workspace": "/home/jarvis/work", "connect_timeout": 10}},
    # Coding jobs (jarvis/coder.py): a coding agent works on a new branch in its own folder. agent: auto | claude |
    # command. command: another agent's command line as a list ('{goal_file}' is replaced by a file holding the goal).
    # tests: {folder name: test command} where the built-in pytest call does not fit. repos: {name: folder}.
    "coder": {"enabled": True, "agent": "auto", "command": [], "minutes": 20, "budget_usd": 2.0, "model": "",
              "bare": True, "gh": True, "tests": {}, "repos": {}},
    "apps": {"aliases": {}},
    "voice": {
        "stt": {"model": "large-v3-turbo", "device": "auto", "language": "en"},
        # engine kokoro = natural voice (bm_daniel); falls back to Piper (`voice`) if its files are missing
        "tts": {"enabled": True, "engine": "kokoro", "kokoro_voice": "bm_daniel", "kokoro_lang": "en-gb",
                "kokoro_model": "kokoro-v1.0.fp16.onnx", "kokoro_voices": "voices-v1.0.bin", "kokoro_gain": 2.0,
                "speed": 1.0, "voice": "en_GB-alan-medium", "voices_dir": "voices", "use_cuda": False},
        "push_to_talk_key": "right ctrl",
        "output_device": "",  # part of the device name, e.g. "Headphones"; empty = Windows default
        "input_device": "",
        "wake": {"model": "hey_jarvis", "threshold": 0.5},
    },
    "history_messages": 80,
    "history_chars": 24000,
    # Helper servers to start automatically (see services.py). Empty = start nothing.
    "services": [],
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path: str | os.PathLike | None = None) -> dict:
    p = Path(path or os.environ.get("JARVIS_CONFIG") or PROJECT_DIR / "config.yaml")
    user_cfg = yaml.safe_load(p.read_text(encoding="utf-8-sig")) if p.exists() else {}
    cfg = _merge(DEFAULTS, user_cfg or {})
    cfg["_config_path"] = str(p)
    return cfg


def resolve_dir(value: str) -> Path:
    p = Path(os.path.expandvars(value)).expanduser()
    if not p.is_absolute():
        p = PROJECT_DIR / p
    p.mkdir(parents=True, exist_ok=True)
    return p.resolve()
