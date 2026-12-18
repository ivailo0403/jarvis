"""Run JARVIS.

    python -m jarvis            text chat (press Enter on an empty line to talk instead)
    python -m jarvis --voice    hold Right Ctrl anywhere to talk; JARVIS answers out loud
    python -m jarvis --wake     say "Hey Jarvis", then your command (experimental)
    python -m jarvis --check    check that Ollama, models, memory and voice are ready
    python -m jarvis --replay   replay past requests to measure the brain (no tool runs)
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from rich.console import Console
from rich.markup import escape
from rich.markdown import Markdown
from rich.panel import Panel

from .agent import Agent
from .brain import build_brains, build_openrouter
from .config import PROJECT_DIR, load_config, resolve_dir
from .memory import build_memory
from .services import start_all
from .tools import Guard, ToolContext, build_registry
from .tools.guard import SAFETY, safety_mode

console = Console()

HELP = """[bold]Commands[/bold]
  /help              this list
  /brain local|cloud|auto  which brain answers (auto: the cloud brain takes over when the local one is stuck);
                     add a model to change the cloud brain, e.g. /brain cloud deepseek/deepseek-v4.1-flash
  /cloud <question>  send one question to the cloud brain, whatever the brain setting
  /remember <fact>   save a fact to long-term memory
  /memory <query>    search long-term memory
  /log               last 10 actions JARVIS took
  /new               save this conversation to memory and start fresh
  /quit              save and exit
  (empty line)       push-to-talk: speak, then press Enter"""


def make_confirm(speaker=None):
    def confirm(summary: str) -> bool:
        if speaker:
            try:
                speaker.speak("I need your go-ahead on screen.")
            except Exception:
                pass
        console.print(Panel(escape(summary), title="[bold yellow]JARVIS wants to[/bold yellow]", border_style="yellow"))
        ans = console.input("[bold yellow]Allow? [y/N] [/bold yellow]").strip().lower()
        return ans in {"y", "yes", "д", "да"}

    return confirm


def start_services(cfg: dict) -> dict[str, bool]:
    if not cfg.get("services"):
        return {}
    data = resolve_dir(cfg["paths"]["data"])
    places = {"root": PROJECT_DIR, "data": data, "home": Path.home()}
    with console.status("Waking up the brain and memory..."):
        status = start_all(cfg, places, data / "logs", say=lambda m: console.print(f"[dim]{escape(m)}[/dim]"))
    for name, ok in status.items():
        if not ok:
            console.print(f"[yellow]! {name} isn't running; see data/logs/{name}.log[/yellow]")
    return status


def build(cfg: dict, speaker=None, dry_run: bool = False) -> Agent:
    data = resolve_dir(cfg["paths"]["data"])
    workspace = resolve_dir(cfg["paths"]["workspace"])
    roots = [workspace] + [resolve_dir(r) for r in cfg["files"]["allowed_roots"]]
    memory = build_memory(cfg, data)
    ctx = ToolContext(workspace=workspace, allowed_roots=roots, data_dir=data, cfg=cfg, memory=memory)
    guard = Guard(ctx, make_confirm(speaker), data / "actions.jsonl",
                  auto_approve=set(cfg["tools"].get("auto_approve") or []), dry_run=dry_run,
                  safety=safety_mode(cfg))
    brain, cloud = build_brains(cfg)
    if cloud is not None:
        cloud.key_file = data / "anthropic.key"  # the same file the dashboard saves the key to
    router = build_openrouter(cfg)
    if router is not None:
        router.key_file = data / "openrouter.key"  # likewise
    on_tool = lambda name, summary: console.print(f"  [dim]⚙ {escape(summary)}[/dim]")
    return Agent(brain, memory, build_registry(cfg), guard, ctx, cfg, cloud=cloud, on_tool=on_tool, openrouter=router)


def load_voice(cfg: dict, need_ears: bool):
    v = cfg["voice"]
    ears = mouth = None
    if need_ears:
        from .voice.audio import set_input_device

        set_input_device(v.get("input_device"))
        from .voice.stt import WhisperSTT, build_vocabulary

        with console.status("Loading speech recognition..."):
            ears = WhisperSTT(v["stt"]["model"], v["stt"]["device"], v["stt"].get("language"),
                              hotwords=build_vocabulary(cfg))
    if v["tts"].get("enabled"):
        try:
            from .voice.tts import build_speaker

            mouth, note = build_speaker(v["tts"], resolve_dir(v["tts"]["voices_dir"]), device=v.get("output_device"))
            if note:
                console.print(f"[yellow]{note}[/yellow]")
        except Exception as e:
            console.print(f"[yellow]Voice output off: {e}[/yellow]")
    return ears, mouth


def show(answer: str, mouth=None) -> None:
    console.print(Panel(Markdown(answer), title="[bold cyan]JARVIS[/bold cyan]", border_style="cyan"))
    if mouth:
        try:
            mouth.speak(answer)
        except Exception as e:
            console.print(f"[dim]speech failed: {e}[/dim]")


def last_actions(agent: Agent, n: int = 10) -> str:
    path = agent.guard.log_path
    if not path.exists():
        return "No actions yet."
    lines = path.read_text(encoding="utf-8").splitlines()[-n:]
    out = []
    for line in lines:
        e = json.loads(line)
        out.append(f"{e['ts']}  [{e.get('decision')}]  {e['summary'].splitlines()[0]}")
    return "\n".join(out)


def text_loop(agent: Agent, cfg: dict, ears=None, mouth=None) -> None:
    import datetime as dt

    h = dt.datetime.now().hour
    hello = "Good morning" if h < 12 else "Good afternoon" if h < 18 else "Good evening"
    console.print(Panel(f"{hello}, {cfg['user']['name']}. Memory: {agent.memory.name}. "
                        f"Brain: {agent.brain.name} ({getattr(agent.brain, 'model', '')}). Type /help for commands.",
                        border_style="cyan"))
    while True:
        try:
            text = console.input("[bold green]You › [/bold green]").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            if ears is None:
                try:
                    ears, _ = load_voice(cfg, need_ears=True)
                except Exception as e:
                    console.print(f"[red]Voice input unavailable: {e}[/red]")
                    continue
            from .voice.audio import record_until_enter

            text = ears.transcribe(record_until_enter())
            if not text:
                console.print("[dim](didn't catch that)[/dim]")
                continue
            console.print(f"[green]You (voice) ›[/green] {text}")
        if text.startswith("/"):
            cmd, _, rest = text.partition(" ")
            if cmd in {"/quit", "/exit"}:
                break
            if cmd == "/help":
                console.print(HELP)
            elif cmd == "/remember" and rest:
                agent.memory.remember(rest)
                console.print("[dim]Saved.[/dim]")
            elif cmd == "/memory":
                console.print(escape("\n".join(agent.memory.recall(rest or "user preferences", 10)) or "Nothing yet."))
            elif cmd == "/log":
                console.print(escape(last_actions(agent)))
            elif cmd == "/new":
                agent.reset()
                console.print("[dim]Conversation saved to memory. Fresh start.[/dim]")
            elif cmd == "/brain":
                try:
                    info = agent.brain_command(rest)
                    console.print(f"[dim]Brain: {info['mode']} (cloud model: {info['cloud']['label']}, "
                                  f"{'connected' if info['cloud']['ready'] else 'not connected yet'})[/dim]")
                except ValueError as e:
                    console.print(escape(str(e)))
            elif cmd == "/cloud" and rest:
                with console.status("Thinking (cloud)..."):
                    show(agent.ask(rest, use_cloud=True), mouth)
            else:
                console.print("Unknown command. /help lists them.")
            continue
        with console.status("Thinking..."):
            answer = agent.ask(text)
        show(answer, mouth)


def voice_loop(agent: Agent, cfg: dict, ears, mouth) -> None:
    import keyboard

    from .voice.audio import record_while_held

    key = cfg["voice"]["push_to_talk_key"]
    console.print(Panel(f"Hold [bold]{key}[/bold] anywhere and speak. Ctrl+C to quit.", border_style="cyan"))
    if mouth:
        mouth.speak("At your service.")
    while True:
        keyboard.wait(key)
        audio = record_while_held(key)
        text = ears.transcribe(audio)
        if not text:
            continue
        console.print(f"[green]You ›[/green] {text}")
        with console.status("Thinking..."):
            answer = agent.ask(text)
        show(answer, mouth)


def wake_loop(agent: Agent, cfg: dict, ears, mouth) -> None:
    from .voice.wake import WakeListener

    w = cfg["voice"]["wake"]
    listener = WakeListener(w["model"], float(w["threshold"]))
    console.print(Panel('Say "Hey Jarvis", then your request. Ctrl+C to quit.', border_style="cyan"))

    def on_command(audio) -> bool:
        text = ears.transcribe(audio)
        if text:
            console.print(f"[green]You ›[/green] {text}")
            show(agent.ask(text), mouth)
        return True

    listener.loop(on_command)


def check(cfg: dict) -> int:
    ok = True
    for name, up in start_services(cfg).items():
        console.print(("[green]✓[/green]" if up else "[red]✗[/red]") + f" service {name}")
        ok = ok and up
    brain, cloud = build_brains(cfg)
    if brain.available():
        console.print(f"[green]✓[/green] Brain ready: {brain.name} ({brain.model})")
    else:
        ok = False
        if brain.name == "ollama":
            console.print(f"[red]✗[/red] Ollama not running or model missing. Start Ollama, then: ollama pull {brain.model}")
        else:
            console.print(f"[red]✗[/red] Model server not reachable at {brain.base_url}. See data/logs/brain.log")
    mem = build_memory(cfg, resolve_dir(cfg["paths"]["data"]))
    mark = "[green]✓[/green]" if mem.name == "openviking" else "[yellow]![/yellow]"
    console.print(f"{mark} Memory backend: {mem.name}" + ("" if mem.name == "openviking" else
                                                          " (OpenViking server not reachable; local fallback in use)"))
    mem.close()
    for mod, label in (("faster_whisper", "speech recognition"), ("piper_tts", "speech output"),
                       ("openwakeword", "wake word"), ("sounddevice", "microphone/speaker"), ("keyboard", "push-to-talk key"),
                       ("pyautogui", "keyboard/mouse control"), ("send2trash", "Recycle Bin deletes")):
        try:
            __import__(mod)
            console.print(f"[green]✓[/green] {label} ({mod})")
        except Exception:
            console.print(f"[yellow]![/yellow] {label}: {mod} not installed")
    if cloud:
        console.print(("[green]✓[/green] Claude brain connected" if cloud.available()
                       else "[dim]-[/dim] Claude brain not connected (optional: add a key on the dashboard)"))
    router = build_openrouter(cfg)
    if router:
        console.print(("[green]✓[/green] OpenRouter key found (python -m jarvis --check-openrouter tries it for real)"
                       if router.available() else
                       "[dim]-[/dim] OpenRouter not connected (optional: pick an OpenRouter model on the dashboard "
                       "and add a key)"))
    console.print(f"[dim]-[/dim] Safety calls (tools.safety: {safety_mode(cfg)}): {SAFETY[safety_mode(cfg)]}")
    return 0 if ok else 1


def check_openrouter(cfg: dict) -> int:
    """Try the OpenRouter key and every ready-made model for real: one made-up question that needs a tool, per
    model. It costs a little (well under a cent on the cheap models, a few cents on the strongest). The key is
    read from data/openrouter.key by the brain itself and is never printed."""
    router = build_openrouter(cfg)
    if router is None:
        console.print("[yellow]OpenRouter is switched off in config.yaml (brain.openrouter.enabled).[/yellow]")
        return 1
    if not router.available():
        console.print("[red]✗[/red] No OpenRouter key on this PC yet. Open the dashboard, pick an OpenRouter model "
                      "under Brain and paste the key there (it is kept in data/openrouter.key).")
        return 1
    acct = router.account()
    mark = {True: "[green]✓[/green]", False: "[red]✗[/red]"}.get(acct.get("ok"), "[yellow]![/yellow]")
    console.print(f"{mark} {escape(str(acct.get('note', '')))}")
    if acct.get("ok") is False:
        return 1
    ok, total = True, 0.0
    for mid in router.models:
        with console.status(f"Asking {escape(str(router.models[mid]['label']))}..."):
            res = router.test(mid)
        total += float(res.get("cost") or 0)
        took = f"{res.get('seconds', 0)} s, ${float(res.get('cost') or 0):.4f}"
        if res.get("ok"):
            console.print(f"[green]✓[/green] {escape(res['label'])} ({escape(mid)}): {' and '.join(res['steps'])}, {took}")
            console.print(f"    [dim]answer: {escape(str(res.get('answer', '')))}[/dim]")
            console.print(f"    [dim]its reasoning: {escape(str(res.get('reasoning', '')))}[/dim]")
        else:
            ok = False
            console.print(f"[red]✗[/red] {escape(res['label'])} ({escape(mid)}): {escape(str(res.get('error', '')))} ({took})")
            near = router.listed(mid.split("/")[0])
            if near and mid not in near:
                console.print(f"    [dim]OpenRouter lists these from {escape(mid.split('/')[0])} today: "
                              f"{escape(', '.join(near[:25]))}[/dim]")
    console.print(f"[dim]This check cost about ${total:.4f}.[/dim]")
    return 0 if ok else 1


def check_safety(cfg: dict) -> int:
    """Put a handful of made-up risky steps (jarvis/safety.py) to the brain that makes the safety check with
    the current settings, and show what it answers and how long it takes. No step is run. On a cloud brain it
    costs a fraction of a cent; on the local one the model server must be running (start JARVIS first), and
    JARVIS's next answer there starts slowly, because the server has read something else in between."""
    from . import safety
    from .usage import Meter

    mode = safety_mode(cfg)
    console.print(f"Safety calls (tools.safety: {mode}): {SAFETY[mode]}")
    if mode == "rules":
        console.print("[dim]No check is made with this setting. This shows how the brain would answer if it were.[/dim]")
    agent = build(cfg, dry_run=True)
    brain = agent.safety_brain()
    cloud = brain is agent.cloud
    label = getattr(brain, "label", "") or getattr(brain, "model", "") or getattr(brain, "name", "the brain")
    console.print(f"The check is made by: {escape(str(label))} ({'cloud' if cloud else 'on this PC'}; "
                  f"brain mode {agent.mode}, tools.safety_brain: {escape(str(cfg['tools'].get('safety_brain', 'auto')))})")
    if not brain.available():
        console.print("[red]✗[/red] That brain can't be reached. " + (
            "Check its key on the dashboard." if cloud else
            "Start JARVIS first (the local model server runs with it), then run this again."))
        return 1
    with console.status(f"Putting {len(safety.TRIALS)} made-up steps to it..."):
        results = safety.try_brain(brain, cfg["assistant"]["name"])
    marks = {"right": "[green]✓[/green]", "careful": "[yellow]![/yellow]", "unread": "[yellow]?[/yellow]"}
    meter = Meter()
    for r in results:
        meter.brain(r["seconds"], r.get("usage"), getattr(brain, "model", "") or "", check=True)
        said = (r["verdict"] or "no answer").upper()
        console.print(f"{marks.get(r['result'], '[red]✗[/red]')} {escape(r['name'])}: {said}, expected "
                      f"{r['want'].upper()} ({r['seconds']} s)")
        console.print(f"    [dim]{escape(str(r.get('error') or r.get('note') or ''))}[/dim]")
    count = lambda kind: sum(r["result"] == kind for r in results)
    bad = count("wrong") + count("error")
    console.print(f"{count('right')} as expected, {count('careful')} more careful than needed (you would be asked), "
                  f"{count('unread')} not readable (you would be asked), {bad} wrong or unanswered. "
                  f"Took {meter.brain_s:.0f} s" + (f", cost about ${meter.cost:.4f}." if cloud else "."))
    return 0 if not bad else 1


def run_replay(cfg: dict, args) -> int:
    """Replay past requests to measure the brain (see jarvis/replay.py). Changes nothing JARVIS knows."""
    from . import replay as R

    data = resolve_dir(cfg["paths"]["data"])
    cases = R.collect_cases(data, limit=args.replay_cases)
    if not cases:
        console.print("[yellow]Nothing to replay yet. Use JARVIS for a while first, or list requests in "
                      "data/replay_cases.json.[/yellow]")
        return 1
    baseline = None
    if args.replay_baseline:  # read it first: a wrong path should not cost a whole run
        try:
            baseline = json.loads(Path(args.replay_baseline).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            console.print(f"[red]Can't read the earlier run {escape(args.replay_baseline)}: {escape(str(e))}[/red]")
            return 1
    start_services(cfg)
    agent = build(cfg, dry_run=True)
    R.prepare(agent, data / "replay")  # no tool runs; memory, the diary and skills are read, never written
    agent.on_tool = lambda name, summary: console.print(f"        [dim]would: {escape(summary)}[/dim]")
    try:
        first = agent.cloud if agent.mode == "claude" else agent.brain
        if first is None or not first.available():  # every request would fail: that measures nothing
            console.print("[red]The brain isn't running, so there is nothing to measure. "
                          "python -m jarvis --check shows what is missing.[/red]")
            return 1
        console.print(f"Replaying {len(cases)} past request{'' if len(cases) == 1 else 's'} on "
                      f"[cyan]{escape(R.brain_label(agent))}[/cyan]. No tool runs and nothing is remembered.")
        if agent.mode != "local" and agent.cloud is not None and agent.cloud.available() and not args.yes:
            which = "are" if agent.mode == "claude" else "can be"
            whom = escape(str(getattr(agent.cloud, "label", "") or "Claude"))
            console.print(f"[yellow]With this brain these requests {which} sent to {whom}, and each answer from "
                          "it costs money.[/yellow]")
            if console.input("Type yes to go ahead: ").strip().lower() != "yes":
                return 1

        def on_case(i, n, r):
            mark = "[green]ok  [/green]" if r.get("worked") else "[red]FAIL[/red]"
            console.print(f"  [{i}/{n}] {mark} {float(r.get('seconds') or 0):6.1f} s  [dim]{escape(r['ask'][:60])}[/dim]")

        run = R.replay(agent, cases, on_case=on_case)
    finally:
        agent.memory.close()
    console.print(Panel(escape(R.report(run, baseline)), title="[bold cyan]Replay[/bold cyan]", border_style="cyan"))
    if args.replay_out:
        Path(args.replay_out).write_text(json.dumps(run, ensure_ascii=False, indent=1), encoding="utf-8")
        console.print(f"[dim]Saved to {escape(args.replay_out)}[/dim]")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="jarvis")
    ap.add_argument("--voice", action="store_true", help="push-to-talk voice mode")
    ap.add_argument("--wake", action="store_true", help='wake-word mode ("Hey Jarvis")')
    ap.add_argument("--speak", action="store_true", help="speak replies in text mode")
    ap.add_argument("--check", action="store_true", help="check the setup and exit")
    ap.add_argument("--check-openrouter", action="store_true",
                    help="try the OpenRouter key and each ready-made model with one small paid question, and exit")
    ap.add_argument("--check-safety", action="store_true",
                    help="put a few made-up risky steps to the brain that makes the safety check (tools.safety); "
                         "nothing is run")
    ap.add_argument("--devices", action="store_true", help="list microphones and speakers/headphones and exit")
    ap.add_argument("--say", metavar="TEXT", help="speak TEXT with JARVIS's voice and exit (sound test)")
    ap.add_argument("--dry-run", action="store_true", help="never actually run tools; show what would happen")
    ap.add_argument("--replay", action="store_true",
                    help="replay past requests (the diary, or data/replay_cases.json) to measure the brain; no tool runs")
    ap.add_argument("--replay-cases", type=int, default=40, metavar="N", help="how many requests to replay (default 40)")
    ap.add_argument("--replay-out", metavar="FILE", help="save the replay as JSON, to compare a later run with")
    ap.add_argument("--replay-baseline", metavar="FILE", help="compare this replay with one saved earlier")
    ap.add_argument("--yes", action="store_true",
                    help="with --replay: don't ask before sending requests to the cloud brain")
    ap.add_argument("--config", help="path to config.yaml")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(message)s")

    cfg = load_config(args.config)
    if args.check:
        return check(cfg)
    if args.check_openrouter:
        return check_openrouter(cfg)
    if args.check_safety:
        return check_safety(cfg)
    if args.devices:
        from .voice.audio import list_devices

        console.print(escape(list_devices()))
        console.print("Put part of a name in config.yaml as voice.output_device / voice.input_device.")
        return 0
    if args.say:
        _, mouth = load_voice(cfg, need_ears=False)
        if mouth is None:
            return 1
        mouth.speak(args.say)
        return 0

    if args.replay:
        return run_replay(cfg, args)

    start_services(cfg)
    voice_mode = args.voice or args.wake
    ears = mouth = None
    if voice_mode or args.speak:
        ears, mouth = load_voice(cfg, need_ears=voice_mode)
    agent = build(cfg, speaker=mouth, dry_run=args.dry_run)
    try:
        if args.wake:
            wake_loop(agent, cfg, ears, mouth)
        elif args.voice:
            voice_loop(agent, cfg, ears, mouth)
        else:
            text_loop(agent, cfg, ears, mouth)
    except KeyboardInterrupt:
        pass
    finally:
        console.print("[dim]Saving memory...[/dim]")
        agent.memory.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
