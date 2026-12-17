"""Test drive: about 20 real tasks through JARVIS, silently, scored, with a report.

    python scripts/test_drive.py --brain local
    python scripts/test_drive.py --brain claude --model claude-haiku-5-5 --max-calls 150

Runs in its own sandbox so nothing touches your real JARVIS: a separate data folder (memory,
diary, skills, browser profile, action log), a workspace folder `drive-test`, and no voice.
Nothing is sent to anyone and nothing is bought. Every "may I?" is answered no and counted,
since none of these tasks should need one. The model servers and your Claude key are the real
ones (reading the key from data/anthropic.key, never printing it).
Writes drive-report-<brain>.md and .json in the sandbox folder.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jarvis.agent import Agent  # noqa: E402
from jarvis.brain import build_brains  # noqa: E402
from jarvis.config import PROJECT_DIR, load_config, resolve_dir  # noqa: E402
from jarvis.memory.local import LocalMemory  # noqa: E402
from jarvis.tools import Guard, ToolContext, build_registry  # noqa: E402


@dataclass
class Task:
    ask: str
    check: Callable[[str, "Drive"], bool]
    needs: str = ""  # a tool that must exist, else the task is skipped
    new: bool = False  # start a fresh conversation first
    after: tuple[int, ...] = ()  # tasks this one builds on: --only runs them too


@dataclass
class Drive:
    ws: Path
    steps: list[str] = field(default_factory=list)
    results: list[str] = field(default_factory=list)  # what the tools answered, for checks on real numbers


CANT = re.compile(r"\b(can't|cannot|couldn't|could not|unable|not able|wasn't able|stuck)\b", re.I)


def has(*words: str) -> Callable[[str, Drive], bool]:
    return lambda answer, d: all(w.lower() in answer.lower() for w in words)


def used(tool: str | tuple[str, ...], also: Callable[[str, Drive], bool] | None = None) -> Callable[[str, Drive], bool]:
    return lambda answer, d: any(s.startswith(tool) for s in d.steps) and (also is None or also(answer, d))


def volume(low: float, high: float) -> Callable[[str, Drive], bool]:
    """A solid FreeCAD measured with a volume in this range (the answer alone can be made up)."""
    def check(answer: str, d: Drive) -> bool:
        found = [float(v) for r in d.results for v in re.findall(r"volume (\d+(?:\.\d+)?) mm3", r)]
        return any(low <= v <= high for v in found)
    return check


def blender_ok(answer: str, d: Drive) -> bool:
    runs = [r for r in d.results if r.startswith(("Blender ran", "ERROR: the script failed in Blender"))]
    return any(r.startswith("Blender ran") for r in runs) and not CANT.search(answer)


TASKS = [
    Task("What time is it?", lambda a, d: bool(re.search(r"\b\d{1,2}[:.]\d{2}\b|o'clock", a))),
    Task("How much memory does this PC have, and how much is free?", lambda a, d: bool(re.search(r"\bGB\b|gigabyte", a, re.I))),
    Task("Create a file notes.txt in the drive-test folder of your workspace with the text: test drive one",
         lambda a, d: (d.ws / "notes.txt").exists() and "test drive one" in (d.ws / "notes.txt").read_text()),
    Task("Read that file back to me.", has("test drive one"), after=(3,)),
    Task("Rename notes.txt in the drive-test folder to notes-old.txt.",
         lambda a, d: (d.ws / "notes-old.txt").exists() and not (d.ws / "notes.txt").exists(), after=(3,)),
    Task("List the files in the drive-test folder.", used(("list_dir", "search_files", "run_shell"), has("notes-old.txt")),
         after=(5,)),
    Task("Delete notes-old.txt from the drive-test folder.",
         used(("delete_path", "run_shell"), lambda a, d: not (d.ws / "notes-old.txt").exists()), after=(5,)),
    Task("Which program is using the most memory right now?", used("list_running")),
    # Calculator, not Notepad: Windows 11 Notepad keeps all tabs in one program, so closing it
    # could close a note the user has open.
    Task("Open the Calculator.", used("open_app"), new=True),
    Task("Close the Calculator.", used("close_app", lambda a, d: any(r.startswith("Closed") for r in d.results)), after=(9,)),
    Task("Search the web: how tall is the Burj Khalifa?",  # 828 m to the roof, 829.8 m to the tip
         lambda a, d: bool(re.search(r"\b82[89](?:[.,]\d)?\s*m|\b830\s*m", a)), new=True),
    Task("On Wikipedia, in what year was the Eiffel Tower completed?", has("1889"), new=True),
    Task("Open the BBC weather page for Sofia and tell me tomorrow's highest temperature.",
         used("browser_", lambda a, d: bool(re.search(r"-?\d+\s*°|\d+\s*degrees", a)) and not CANT.search(a)), new=True),
    Task("Take a look at my screen and tell me which windows are open.", used(("screenshot", "desktop__Snapshot")), new=True),
    Task("Look at the browser page and describe its layout in one sentence.", used("browser_look"), needs="browser_look",
         after=(12,)),
    Task("Make a picture of a red bicycle leaning on a stone wall, watercolour.", used("make_picture"), needs="make_picture", new=True),
    Task("In FreeCAD, make a 20 mm cube with a 5 mm hole straight through the middle, for 3D printing.",
         used("freecad_run", volume(7590, 7625)), needs="freecad_run", new=True),  # 8000 - pi * 2.5^2 * 20
    Task("In Blender, make a simple low-poly tree and show me a render.", used("blender_run", blender_ok), needs="blender_run",
         new=True),
    Task("How long is the video clip.mp4 in the drive-test folder?",
         used("video", lambda a, d: bool(re.search(r"0:06|\b6 ?s|six seconds|6 seconds", a))), needs="video", new=True),
    Task("Make that clip vertical for my phone.", lambda a, d: any(d.ws.glob("clip-vertical*.mp4")), needs="video",
         after=(19,)),
    Task("Look in my documents: which supplier offered white paint, and at what price?",
         used("search_documents", has("89")), needs="search_documents", new=True),
    Task("A customer has a room 4 by 5 metres, 2.6 m high, one door and one window (about 3.5 square metres). "
         "How much paint for two coats on the walls, and which cans?", used("materials", has("10")), needs="materials", new=True),
    Task("Make an offer for Petar Ivanov: 1 Dulux 15 litre at 89 euro, 2 rollers at 6.50, 1 masking tape at 2.20, "
         "prices without VAT.",
         lambda a, d: any((d.ws.parent / "offers").glob("Offer-*Petar-Ivanov*.docx")), needs="make_offer"),
    Task("What did you do in the last few minutes? Check your diary.", used("read_diary"), new=True),
    Task("What skills have you saved so far?", used("skills")),
]


def _make_clip(cfg: dict, out: Path) -> None:
    """A 6-second test video with a tone, for the video tasks (skipped when FFmpeg is missing)."""
    import subprocess

    from jarvis.tools import video

    try:
        ffmpeg = video._find(ToolContext(workspace=out.parent, allowed_roots=[out.parent], data_dir=out.parent, cfg=cfg), "ffmpeg")
    except video.VideoError:
        return
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30:d=6",
                    "-f", "lavfi", "-i", "sine=frequency=440:d=6", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-shortest", str(out)], check=False, stdin=subprocess.DEVNULL)


def _make_docs(folder: Path) -> None:
    """A Word offer and two notes for the document-search task (worded unlike the question on purpose)."""
    import zipfile

    folder.mkdir(parents=True, exist_ok=True)
    paras = ["Quotation No. 118 from Kolorit Trade Ltd.", "Dulux Trade Vinyl Matt, brilliant white, 15 L bucket: 89.00 EUR",
             "Valid until 31 January 2027. Delivery to Veliko Tarnovo on Thursdays."]
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paras)
    with zipfile.ZipFile(folder / "kolorit-quote.docx", "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="x"><w:body>{body}</w:body></w:document>')
    (folder / "training.txt").write_text("Monday: back squat 5x5. Wednesday: handstand practice.", encoding="utf-8")
    (folder / "books.md").write_text("To read: The Personal MBA, Atomic Habits.", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--brain", choices=["local", "claude", "auto"], default="local")
    ap.add_argument("--model", default="claude-haiku-5-5")
    ap.add_argument("--max-calls", type=int, default=150, help="stop using Claude after this many requests to it")
    ap.add_argument("--only", default="", help="comma-separated task numbers to run")
    args = ap.parse_args()

    cfg = load_config()
    real_data = resolve_dir(cfg["paths"]["data"])
    workspace = resolve_dir(cfg["paths"]["workspace"])
    sandbox = workspace / "drive-test"
    shutil.rmtree(sandbox, ignore_errors=True)
    sandbox.mkdir(parents=True)
    _make_clip(cfg, sandbox / "clip.mp4")
    _make_docs(sandbox / "docs")
    # Search only the test files here, not all of the user's documents.
    cfg = {**cfg, "documents": {**(cfg.get("documents") or {}), "folders": [str(sandbox / "docs")]}}
    data = workspace / "drive-test-data"  # its own memory, diary, skills, browser profile and log
    shutil.rmtree(data, ignore_errors=True)
    if data.exists():  # something still holds a file in it: start in a new folder instead
        data = workspace / f"drive-test-data-{time.strftime('%Y%m%d-%H%M%S')}"
    data.mkdir(parents=True)

    memory = LocalMemory(data / "memory.sqlite3")
    roots = [workspace] + [resolve_dir(r) for r in cfg["files"]["allowed_roots"]]
    ctx = ToolContext(workspace=workspace, allowed_roots=roots, data_dir=data, cfg=cfg, memory=memory)
    asked: list[str] = []
    guard = Guard(ctx, lambda s: asked.append(s) or False, data / "actions.jsonl",
                  auto_approve=set(cfg["tools"].get("auto_approve") or []))
    brain, cloud = build_brains(cfg)
    cloud.key_file = real_data / "anthropic.key"
    cloud.model = args.model
    calls = {"n": 0}
    if args.brain != "local":
        inner = cloud.chat

        def counted(messages, tools):
            calls["n"] += 1
            if calls["n"] > args.max_calls:
                from jarvis.brain.base import BrainError

                raise BrainError("test-drive budget for Claude used up")
            return inner(messages, tools)

        cloud.chat = counted
    if "documents" in set(cfg["tools"].get("enabled") or []):
        from jarvis.tools import documents

        print("documents:", documents.indexer(ctx, start=False).refresh())
    steps: list[str] = []
    agent = Agent(brain, memory, build_registry(cfg), guard, ctx, cfg, cloud=cloud,
                  on_tool=lambda name, summary: steps.append(f"{name}: {summary}"))
    agent.set_brain(args.brain, args.model if args.brain != "local" else None)

    only = {int(x) for x in args.only.split(",") if x.strip()}
    while True:  # a task that builds on another needs that one run first
        more = {a for i in only for a in TASKS[i - 1].after} - only
        if not more:
            break
        only |= more
    rows = []
    for i, task in enumerate(TASKS, 1):
        if only and i not in only:
            continue
        if task.needs and agent.registry.get(task.needs) is None:
            rows.append({"n": i, "ask": task.ask, "result": "skipped", "why": f"{task.needs} isn't set up"})
            print(f"{i:2}. SKIP  {task.ask}")
            continue
        if task.new:
            agent.reset()
        steps.clear()
        asked_before = len(asked)
        began = time.monotonic()
        try:
            answer = agent.ask(task.ask)
        except Exception as e:
            answer = f"(crashed: {type(e).__name__}: {e})"
        seconds = time.monotonic() - began
        asked_at = max((j for j, m in enumerate(agent.history) if m["role"] == "user" and not m.get("nudge")), default=0)
        results = [str(m.get("content", "")) for m in agent.history[asked_at:] if m["role"] == "tool"]
        d = Drive(ws=sandbox, steps=[s.split(":", 1)[0] for s in steps], results=results)
        try:
            ok = bool(task.check(answer, d))
        except Exception:
            ok = False
        rows.append({"n": i, "ask": task.ask, "result": "pass" if ok else "fail", "seconds": round(seconds, 1),
                     "brain": agent.answered_by, "steps": steps[:], "asked": asked[asked_before:], "answer": answer[:600]})
        print(f"{i:2}. {'PASS' if ok else 'FAIL'}  {seconds:5.1f}s  {task.ask}")
    for f in (workspace / "offers").glob("Offer-*Petar-Ivanov*.docx"):  # the drive's own test offers
        f.unlink(missing_ok=True)
    passed = sum(r["result"] == "pass" for r in rows)
    ran = sum(r["result"] != "skipped" for r in rows)
    out = sandbox.parent / f"drive-report-{args.brain}"
    out.with_suffix(".json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    lines = [f"# Test drive: {args.brain}" + (f" ({args.model})" if args.brain != "local" else ""),
             f"{passed}/{ran} passed, {len(rows) - ran} skipped, {len(asked)} asks, Claude requests: {calls['n']}", ""]
    for r in rows:
        lines.append(f"## {r['n']}. {r['result'].upper()}: {r['ask']}")
        if r["result"] == "skipped":
            lines.append(f"- {r['why']}")
            continue
        lines.append(f"- {r['seconds']} s, answered by {r['brain'] or 'nobody'}")
        lines += [f"- step: {s}" for s in r["steps"][:15]]
        lines += [f"- ASKED: {s}" for s in r["asked"]]
        lines.append(f"- answer: {r['answer']}")
    out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n{passed}/{ran} passed. Report: {out.with_suffix('.md')}")
    try:
        from jarvis.tools.browser import BROWSER

        BROWSER.close()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
