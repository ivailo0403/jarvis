"""Strix (open-source AI pentesting agents, github.com/usestrix/strix) connected to JARVIS.

strix_scan: start a Strix run on a target. A folder of your own code, or a git repository URL, is
            reviewed as code; any other URL, host or IP is a live target. Approving the scan's one
            confirm prompt (which names the target and says so) authorizes that target in the security
            lab and adds it to the authorized list, so there is no separate authorize_target step; a
            target already authorized just reuses its grant. Every run is logged.
strix_runs: the runs in Strix's strix_runs folder, newest first, with how many findings each has.
strix_report: one run's findings (title and severity) and the start of its report.
strix_model: change which AI model Strix scans with (JARVIS's OpenRouter models, plus strix.models).

Strix runs its agents in its own Docker sandbox, so Docker Desktop must be running. JARVIS does not
install Strix: point strix.command in config.yaml at its strix.exe (for example the one in its .venv),
or put strix on PATH. Its AI model is the one picked on the Strix screen (or with strix_model), else strix.model, else
STRIX_LLM. An "openrouter/" model uses JARVIS's own OpenRouter key; "My own LLM" (local/jarvis) uses JARVIS's
local model server from brain.local with its key; any other model uses LLM_API_KEY. The key is handed to Strix
in its environment only, never written into the log or a result.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from ..security import authz as A
from .. import settings
from . import progs
from .registry import Registry, Risk, Tool, ToolContext, params

PATTERNS = [r"strix\.venv\Scripts\strix.exe", r"Programs\strix\strix.exe"]
CODE_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org")
SEVERITY = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
MODES = ("quick", "standard", "deep")
LOCAL = "local/jarvis"  # JARVIS's own local model (brain.local), on this PC
SETTING = "strix_model"  # the model picked on the dashboard, kept in data/settings.json


def conf(cfg: dict) -> dict:
    return cfg.get("strix") or {}


def exe(cfg: dict) -> str | None:
    c = conf(cfg).get("command")
    if c:
        return str(c) if Path(str(c)).exists() else None
    return progs.find(cfg, "strix", PATTERNS, ["strix"])


def folder(ctx: ToolContext) -> Path:
    """Where Strix is run, so its strix_runs folder lands here (strix.folder, else data/strix)."""
    f = conf(ctx.cfg).get("folder")
    return Path(str(f)).expanduser() if f else Path(ctx.data_dir) / "strix"


def runs_dir(ctx: ToolContext) -> Path:
    return folder(ctx) / "strix_runs"


def model(cfg: dict, data_dir: Path | None = None) -> str:
    """The model Strix scans with: the one picked on the dashboard (or by voice), else strix.model, else STRIX_LLM."""
    picked = settings.load(data_dir).get(SETTING) if data_dir else ""
    return str(picked or conf(cfg).get("model") or os.environ.get("STRIX_LLM") or "")


def choices(cfg: dict) -> list[dict]:
    """The models to pick from: JARVIS's own OpenRouter models (plus any added in brain.openrouter.models),
    then any in strix.models ({"provider/model": "Name"}, for a non-OpenRouter key)."""
    from ..brain.openrouter import MODELS, more_models

    o = ((cfg.get("brain") or {}).get("openrouter") or {}).get("models") or {}
    out = [{"id": LOCAL, "label": "My own LLM (JARVIS's local model)",
            "about": "free and private, but its small context usually can't hold a scan; best for tiny targets, else a cloud model"}]
    out += [{"id": "openrouter/" + k, "label": v.get("label") or k, "about": v.get("about") or ""}
            for k, v in {**MODELS, **more_models(o)}.items()]
    extra = conf(cfg).get("models") or {}
    for k, v in extra.items() if isinstance(extra, dict) else []:
        if "/" in str(k) and all(c["id"] != str(k) for c in out):
            out.append({"id": str(k), "label": str(v or k), "about": ""})
    return out


def find_choice(cfg: dict, want: str) -> dict | None:
    w = str(want or "").strip().lower()
    return next((c for c in choices(cfg) if w and w in (c["id"].lower(), c["label"].lower(),
                                                         c["id"].lower().removeprefix("openrouter/"))), None)


def _not_a_choice(cfg: dict) -> str:
    return "ERROR: Strix can't use that model. Pick one of: " + "; ".join(f"{c['label']} ({c['id']})" for c in choices(cfg))


def pick_model(ctx: ToolContext, model: str) -> str:
    hit = find_choice(ctx.cfg, model)
    if not hit:
        return _not_a_choice(ctx.cfg)
    settings.save(Path(ctx.data_dir), **{SETTING: hit["id"]})
    return f"Strix now scans with {hit['label']} ({hit['id']})."


def authorize_web(ctx: ToolContext, target: str):
    """A grant for a live web/host target, creating one if the user just approved this scan.

    strix_scan is a CONFIRM, never-auto tool whose prompt names the exact target and says that
    approving authorizes security testing of it and that the user owns it or has permission. So
    reaching here means the user gave that yes: we record the grant (which adds the target to the
    authorized list) and return it, exactly as authorize_target would, with the user's claim of
    ownership/permission as its basis. A target already authorized reuses its grant. Returns the
    Grant, or an error string if it can't be authorized (e.g. a public range too broad for the lab)."""
    box = A.store(ctx)
    g = box.find("web", target)
    if g is not None:
        box.audit("allowed", {"tool": "strix", "kind": "web", "target": target, "grant": g.id, "basis": g.basis})
        return g
    by = (ctx.cfg.get("user") or {}).get("name", "") if hasattr(ctx, "cfg") else ""
    try:
        return box.grant("web", target, "written-permission",
                         permission_ref="confirmed by the user when approving the Strix scan",
                         by=by, note="authorized by approving a Strix scan in the dashboard",
                         evidence=getattr(ctx, "request", "") or "")
    except ValueError as e:
        return f"ERROR: Strix can't authorize {target}: {e}"


def local_llm(cfg: dict) -> tuple[str, str, str]:
    """(Strix's model name, API base, key) for JARVIS's own local model server (brain.local)."""
    from ..brain import _api_key

    local = (cfg.get("brain") or {}).get("local") or {}
    if local.get("backend", "ollama") == "openai":  # llama.cpp llama-server or LM Studio
        return ("openai/" + str(local.get("model") or "jarvis"), str(local.get("base_url") or "http://127.0.0.1:8080/v1"),
                _api_key(local, cfg))
    return ("ollama/" + str(local.get("model") or "qwen3.5:9b"), str(local.get("host") or "http://localhost:11434"), "")


def llm_env(ctx: ToolContext, mdl: str) -> tuple[dict, str]:
    """What Strix needs in its environment for this model, and the key in it (to mask in its output)."""
    if mdl == LOCAL:
        name, base, key = local_llm(ctx.cfg)
        env = {"STRIX_LLM": name, "LLM_API_BASE": base}
        if key and key != "none":
            env["LLM_API_KEY"] = key
            return env, key
        return env, ""
    key = _key(ctx, mdl)
    return ({"STRIX_LLM": mdl, "LLM_API_KEY": key} if key else {"STRIX_LLM": mdl}), key


def _key(ctx: ToolContext, mdl: str) -> str:
    """An openrouter/ model takes JARVIS's own OpenRouter key first (so a stray LLM_API_KEY for another
    service can't be sent to OpenRouter); any other model takes LLM_API_KEY."""
    if mdl.startswith("openrouter/"):
        if os.environ.get("OPENROUTER_API_KEY"):
            return os.environ["OPENROUTER_API_KEY"]
        try:
            key = (Path(ctx.data_dir) / "openrouter.key").read_text(encoding="utf-8").strip()
        except OSError:
            key = ""
        if key:
            return key
    return os.environ.get("LLM_API_KEY", "")


def kind_of(target: str, ctx: ToolContext | None = None) -> str:
    """'code' for a git repository URL, 'web' for any other URL, host or IP, 'folder' for a path."""
    t = target.strip()
    if re.match(r"^(https?|git|ssh)://", t, re.I) or t.startswith("git@"):
        host = A._norm_host(t) if "://" in t else t.split("@", 1)[-1].split(":", 1)[0].lower()
        if t.endswith(".git") or host in CODE_HOSTS or host.endswith(tuple("." + h for h in CODE_HOSTS)):
            return "code"
        return "web"
    if re.match(r"^[A-Za-z]:[\\/]", t) or t.startswith(("/", "~", ".", "\\")) or "\\" in t:
        return "folder"
    if ctx is not None:
        try:
            if ctx.resolve(t).is_dir():
                return "folder"
        except Exception:
            pass
    return "web"  # a bare host name or IP address


def _load(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _target_of(record: dict) -> str:
    items = record.get("targets_info") or []
    names = [str(i.get("original") or i.get("value") or "") for i in items if isinstance(i, dict)]
    return ", ".join(n for n in names if n) or str(record.get("target") or "")


def _findings(run: Path) -> list[dict]:
    found = _load(run / "vulnerabilities.json", [])
    out = [{"id": str(f.get("id", "")), "title": str(f.get("title", "")), "severity": str(f.get("severity", "")).lower()}
           for f in found if isinstance(f, dict)] if isinstance(found, list) else []
    return sorted(out, key=lambda f: SEVERITY.get(f["severity"], 5))


def runs(ctx: ToolContext, limit: int = 20) -> list[dict]:
    base = runs_dir(ctx)
    if not base.is_dir():
        return []
    rows = []
    for d in base.iterdir():
        rec = d / "run.json"
        if not rec.is_file():
            continue
        r = _load(rec, {})
        r = r if isinstance(r, dict) else {}
        f = _findings(d)
        rows.append({"name": d.name, "folder": str(d), "target": _target_of(r), "status": str(r.get("status") or "unknown"),
                     "started": str(r.get("start_time") or ""), "mtime": rec.stat().st_mtime, "findings": len(f),
                     "worst": f[0]["severity"] if f else "", "report": str(d / "penetration_test_report.md")
                     if (d / "penetration_test_report.md").is_file() else ""})
    rows.sort(key=lambda x: x["mtime"], reverse=True)
    return rows[:limit]


def status(ctx: ToolContext) -> dict:
    b, mdl = exe(ctx.cfg), model(ctx.cfg, Path(ctx.data_dir))
    latest = runs(ctx, 10)
    return {"installed": bool(b), "path": b or "", "model": mdl, "key": mdl == LOCAL or bool(_key(ctx, mdl)),
            "folder": str(folder(ctx)), "runs": latest,
            "findings": _findings(Path(latest[0]["folder"]))[:30] if latest else [], "modes": list(MODES), "choices": choices(ctx.cfg),
            "budget": float(conf(ctx.cfg).get("max_budget_usd") or 2)}


def scan(ctx: ToolContext, target: str, mode: str = "quick", instruction: str = "", budget_usd: float = 0,
         model_id: str = "") -> str:
    b = exe(ctx.cfg)
    if not b:
        return "ERROR: Strix isn't connected yet. Set strix.command in config.yaml to its strix.exe."
    target = str(target or "").strip()
    if not target:
        return "ERROR: give Strix a target: a folder of code, a repository URL, or a web address you own."
    if model_id:
        hit = find_choice(ctx.cfg, model_id)
        if not hit:
            return _not_a_choice(ctx.cfg)
        mdl = hit["id"]
    else:
        mdl = model(ctx.cfg, Path(ctx.data_dir))
    if not mdl:
        return "ERROR: Strix has no AI model set. Put one in strix.model in config.yaml (e.g. openrouter/<model>)."
    key = _key(ctx, mdl)
    if not key and mdl != LOCAL and not mdl.startswith(("ollama/", "chatgpt/")):
        return "ERROR: Strix has no key for its AI model (LLM_API_KEY, or JARVIS's OpenRouter key for openrouter/ models)."
    kind, grant = kind_of(target, ctx), None
    if kind == "folder":
        p = ctx.resolve(target)
        if not p.is_dir():
            return f"ERROR: there is no folder {p}."
        if not ctx.inside_roots(p):
            return f"BLOCKED: {p} is outside the folders JARVIS may use."
        target = str(p)
    elif kind == "web":
        grant = authorize_web(ctx, target)
        if isinstance(grant, str):  # an error, e.g. a public range too broad to authorize
            return grant
    mode = mode if mode in MODES else "quick"
    budget = float(budget_usd or conf(ctx.cfg).get("max_budget_usd") or 2)
    argv = [b, "--non-interactive", "--target", target, "--scan-mode", mode, "--max-budget-usd", f"{budget:g}"]
    if instruction:
        argv += ["--instruction", str(instruction)[:2000]]
    cwd = folder(ctx)
    cwd.mkdir(parents=True, exist_ok=True)
    env, key = llm_env(ctx, mdl)
    t0 = time.time()
    code, out = progs.run(argv, timeout=float(conf(ctx.cfg).get("timeout") or 7200), cwd=str(cwd), env=env, stopped=ctx.stopped)
    if key:
        out = out.replace(key, "***")
    if kind == "web":
        A.store(ctx).ran("strix", "web", target, argv, grant, progs.tail(out, 300))
    latest = runs(ctx, 1)
    run = latest[0] if latest and latest[0]["mtime"] >= t0 - 5 else None
    if code not in (0, 2) or not run:
        return f"ERROR: Strix stopped (exit {code}). {progs.tail(out, 500)}"
    found = _findings(Path(run["folder"]))
    head = (f"Strix finished {mode} scan of {target} in {(time.time() - t0) / 60:.0f} min: "
            f"{len(found)} finding(s). Run: {run['name']} ({run['folder']}).")
    return head + ("\n" + "\n".join(f"- [{f['severity'] or '?'}] {f['title']}" for f in found[:20]) if found else "")


def report(ctx: ToolContext, run: str = "") -> str:
    all_runs = runs(ctx, 200)
    if not all_runs:
        return "No Strix runs yet."
    pick = next((r for r in all_runs if r["name"] == run), None) if run else all_runs[0]
    if not pick:
        return f"ERROR: there is no Strix run called {run}. Recent: " + ", ".join(r["name"] for r in all_runs[:8])
    found = _findings(Path(pick["folder"]))
    text = (f"Strix run {pick['name']} on {pick['target'] or '?'} ({pick['status']}): {len(found)} finding(s).\n"
            + "\n".join(f"- [{f['severity'] or '?'}] {f['title']}" for f in found[:40]))
    if pick["report"]:
        text += "\n\nReport:\n" + Path(pick["report"]).read_text(encoding="utf-8", errors="replace")[:4000]
    return text


def list_runs(ctx: ToolContext) -> str:
    rows = runs(ctx)
    if not rows:
        return "No Strix runs yet."
    return "\n".join(f"{r['name']}: {r['target'] or '?'}, {r['status']}, {r['findings']} finding(s)"
                     + (f", worst {r['worst']}" if r["worst"] else "") for r in rows)


def _describe_scan(a: dict) -> str:
    """The one line the confirm prompt shows. For a live web/host target it says plainly that
    approving also authorizes testing that target, so the user's Allow is an informed yes."""
    target, mode = str(a.get("target", "")), a.get("mode", "quick")
    if kind_of(target) == "web":
        return (f"Strix {mode} scan of {target}. Approving authorizes security testing of {target} and "
                f"adds it to your authorized list — do this only for a site or server you own or have "
                f"written permission to test.")
    return f"Strix {mode} scan of {target}"


def register(reg: Registry) -> None:
    reg.add(Tool("strix_scan", "Run Strix, the AI pentesting agents, on a target: a folder of the user's own code, a git "
                 "repository URL, or a web app/host. Approving the scan of a live web/host target also authorizes that "
                 "target (the user owns it or has permission). Runs in Strix's Docker sandbox and can take a long time; "
                 "mode quick is fastest. Returns the findings.",
                 params(["target"], target={"type": "string", "description": "a code folder, repository URL, or authorized URL/host"},
                        mode={"type": "string", "enum": list(MODES)},
                        instruction={"type": "string", "description": "optional focus, e.g. 'check the login flow'"},
                        budget_usd={"type": "number", "description": "most it may spend on the AI model (default from config)"},
                        model_id={"type": "string", "description": "a model for this scan only (default: the picked one)"}),
                 scan, risk=Risk.CONFIRM, never_auto=True, describe=_describe_scan))
    reg.add(Tool("strix_model", "Change which AI model Strix scans with from now on (kept after a restart). Choices: "
                 + "; ".join(f"{c['label']} ({c['id']})" for c in choices({})) + ".",
                 params(["model"], model={"type": "string", "description": "the model's name or id"}), pick_model,
                 describe=lambda a: f"Strix model: {a.get('model', '')}"))
    reg.add(Tool("strix_runs", "List the Strix scan runs with their targets and how many findings each has.",
                 params([]), list_runs))
    reg.add(Tool("strix_report", "Read one Strix run's findings and report (the newest if no run name is given).",
                 params([], run={"type": "string", "description": "run name from strix_runs"}), report))
