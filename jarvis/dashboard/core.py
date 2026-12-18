"""What the dashboard does, independent of HTTP, so it can be tested without a browser."""

from __future__ import annotations

import json
import logging
import queue
import re
import threading
import time
import uuid
from collections import OrderedDict, deque
from typing import Any, Callable

from ..agent import steps_summary

log = logging.getLogger(__name__)


YES = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "allow", "allow it", "approve", "approved", "go ahead", "go on",
       "do it", "yes do it", "yes please", "please do", "confirm", "confirmed", "affirmative", "yes go ahead", "да", "добре", "давай"}
NO = {"no", "nope", "nah", "don't", "dont", "do not", "don't do it", "stop", "cancel", "deny", "refuse", "no thanks",
      "no thank you", "negative", "no don't", "не", "недей", "спри"}


def yes_or_no(text: str) -> bool | None:
    """A short spoken or typed answer to "may I?": True, False, or None when it is something else."""
    words = re.sub(r"[^\w' ]+", " ", text.lower()).split()
    if not words or len(words) > 4:
        return None
    said = " ".join(w for w in words if w not in ("sir", "jarvis", "please")) or " ".join(words)
    return True if said in YES else False if said in NO else None


def _spoken(summary: str) -> str:
    """A "may I?" summary that sounds right aloud: long paths shortened to their last part."""
    text = re.sub(r"(?:[A-Za-z]:)?[\\/](?:[^\\/\s]+[\\/])+([^\\/\s]+)", r"\1", summary)
    return text.rstrip(". ")[:140]


class Stopped(Exception):
    """Raised inside a request when the user presses Stop."""


def _chunks(text: str, least: int = 60) -> list[str]:
    """What to say, in pieces: the first sentence alone (so speech starts quickly), then sentences
    joined into pieces of at least `least` characters (fewer seams in the voice)."""
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]
    if not sentences:
        return []
    out = _split_long(sentences[0])
    for s in sentences[1:]:
        if len(out) > 1 and len(out[-1]) < least:
            out[-1] += " " + s
        else:
            out.append(s)
    return out


def _split_long(sentence: str, longer_than: int = 70, least: int = 15) -> list[str]:
    """A long first sentence is cut at its first comma, so the voice can start sooner."""
    if len(sentence) <= longer_than:
        return [sentence]
    cut = sentence.find(", ", least)
    if cut < 0 or len(sentence) - cut < least:
        return [sentence]
    return [sentence[:cut + 1], sentence[cut + 2:]]


class Hub:
    """Fan-out of live events to every open dashboard page."""

    def __init__(self) -> None:
        self._subs: set[queue.Queue] = set()
        self._lock = threading.Lock()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=500)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    def publish(self, event: dict[str, Any]) -> None:
        event.setdefault("ts", time.time())
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(event)
            except queue.Full:  # a page that stopped reading; it will resync on reload
                pass


class Core:
    """One JARVIS conversation shared by the page, the mic button and the push-to-talk key."""

    def __init__(self, agent, cfg: dict, confirm_timeout: float = 120.0, hub: Hub | None = None) -> None:
        self.agent = agent
        self.cfg = cfg
        self.hub = hub or Hub()
        self.transcript: deque[dict[str, Any]] = deque(maxlen=400)
        self.state = "idle"  # idle | listening | thinking | speaking
        self.started = time.time()
        self.last_seconds: float | None = None
        self.confirm_timeout = confirm_timeout
        self._chat_lock = threading.Lock()  # held from the moment a request is accepted until it is answered
        self._say_lock = threading.Lock()
        self._speech_turn = 0  # goes up each time the user interrupts, so older speech is dropped
        self._stop = threading.Event()
        self._closed = False
        self._pending: dict[str, dict[str, Any]] = {}
        self.speaker = None  # set by voice.py once the voice is loaded
        self.speak_enabled = bool(cfg.get("voice", {}).get("tts", {}).get("enabled", True))
        self.voice_ready = False
        self.voice_note = ""
        self.memory_note = ""  # shown in the Memory panel: still starting, or why it is the simple one
        self.memory_warn = False
        # The dashboard answers "may I?" questions and shows tool activity itself.
        agent.guard.confirm = self.confirm
        agent.on_tool = self.on_tool
        agent.on_tool_done = self.on_tool_done  # a tool JARVIS runs itself shows on the Apps view too
        agent.ctx.stopped = self._stop.is_set  # long tool jobs (video, pictures) check this and end early
        # Everything the agent does runs on this one thread. Browser automation insists on it:
        # the thread that opens the browser must make every later call.
        self._jobs: queue.Queue = queue.Queue()
        self._worker = threading.Thread(target=self._work, name="jarvis-agent", daemon=True)
        self._worker.start()
        self.clock = None
        self.notifier = None  # set to the tray icon's notify when there is one
        self.power = None  # the helper servers (power.py), set by the dashboard: lets a stopped brain be restarted
        self.docs = None  # the document indexer (tools/documents.py), started by the dashboard
        self.telegram = None  # the phone bridge (telegram.py), started by the dashboard
        self.defense = None  # the Defense alert loop (tools/defense.py), started by the dashboard
        self.source = ""  # where the request being answered came from: text, voice, telegram
        # The Apps view: tools the user runs from a form, without asking JARVIS (apps.py).
        from . import apps

        self.extra_tools = apps.extra_tools()
        self.thumbs = apps.Thumbs()
        self.app_jobs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self.jobs_running = 0
        self._jobs_lock = threading.Lock()
        self._job_here = threading.local()  # the Apps job this thread is running, so its "may I?" shows on its card
        if agent.registry.get("remind_me") is not None:  # reminders and timers are given while the dashboard runs
            from .. import reminders

            self.clock = reminders.Clock(reminders.store(agent.ctx), self.remind).start()
        self.phone = None
        if agent.registry.get("ai_call") is not None:  # JARVIS's own phone line (jarvis/phone)
            from .. import phone

            self.phone = phone.line_for(agent.ctx.data_dir, cfg)
            self.phone.listeners.append(self.phone_event)
            if self.phone.configured() and self.phone.settings().get("answering"):
                threading.Thread(target=self._phone_answering_again, name="phone-start", daemon=True).start()
        # Memory learns in quiet moments only, never while a question is being answered: both use the
        # local model, and together they overflowed its window and slowed the answer to minutes.
        mcfg = cfg.get("memory") or {}
        self.quiet_after = float(mcfg.get("learn_after_idle", 90))  # seconds without a question
        self._pace = float(mcfg.get("learn_check", 15))  # how often to look
        self.settle_wait = float(mcfg.get("learn_wait", 240))  # longest wait for learning to finish
        self._rewarm = False  # learning ran: warm the local brain again once it's done
        self._warm_asked = ""  # the instructions + tools version a warm-up was last asked for
        self._last_active = time.time()
        self._hold_commits(agent.memory)
        threading.Thread(target=self._learn_when_quiet, name="memory-pace", daemon=True).start()

    @staticmethod
    def _hold_commits(memory) -> None:
        if hasattr(memory, "auto_commit"):
            memory.auto_commit = False

    def _learn_when_quiet(self) -> None:
        """Commit the talk to memory once JARVIS has been quiet a while. Learning runs the local model
        over a long prompt, which pushes JARVIS's warmed instructions and tool list out of llama-server
        (one slot): when it's done, warm them again, so the next question starts in about a second
        instead of ~45 (measured on the home PC)."""
        while not self._closed:
            time.sleep(self._pace)
            memory = self.agent.memory
            if self._closed or self.busy() or time.time() - self._last_active < self.quiet_after:
                continue
            if self._rewarm:
                self._rewarm_after_learning(memory)
                continue
            if self._stale_warm():
                self.warm_up()  # a plug-in joined late or tools changed since the warm-up: read them now
                continue
            due = getattr(memory, "due", None)
            if due is None:
                continue
            try:
                if not due():
                    continue
            except Exception:
                continue

            def learn() -> None:
                if not self.busy():
                    try:
                        self.agent.memory.commit()
                        self._rewarm = True
                    except Exception as e:  # memory down: the lines wait for the next quiet moment
                        log.info("memory commit skipped: %s", e)

            self.on_worker(learn, wait=False)

    def _stale_warm(self) -> bool:
        """True once per change: the local brain's instructions or steady tools differ from what it read."""
        agent = self.agent
        if getattr(agent, "mode", "claude") == "claude" or not hasattr(agent, "prefix_sig"):
            return False
        try:
            now = agent.prefix_sig()
            if not agent.warm_sig or now == agent.warm_sig or now == self._warm_asked:
                return False
        except Exception:
            return False
        self._warm_asked = now  # asked once for this version, even if that warm-up fails
        return True

    def _rewarm_after_learning(self, memory) -> None:
        settle = getattr(memory, "settle", None)
        if settle is not None:
            try:
                settle(self.settle_wait)  # until the memory server has finished with the model
            except Exception:
                pass
        if self._closed or self.busy():
            return  # a question came in meanwhile: it warms things itself; try again when quiet
        self._rewarm = False
        if getattr(self.agent, "mode", "local") != "claude":
            self.warm_up()

    def warm_up(self) -> None:
        """Warm the local brain on the agent's thread, so a question asked meanwhile simply waits for it."""
        def run() -> None:
            try:
                self.agent.warm_up()
            except Exception as e:
                log.warning("warm-up failed: %s", e)

        self.on_worker(run, wait=False)

    def busy(self) -> bool:
        """JARVIS is answering, listening or speaking (background work waits for this to end)."""
        return self._chat_lock.locked() or self.state != "idle" or self.jobs_running > 0

    def _heal_brain(self) -> None:
        """The local brain's server stopped while the others run (it crashed, or something else held its
        port at start-up): start it again before answering, instead of saying the brain is offline."""
        p = self.power
        if p is None or p.changing or p.starting or self.agent.brain_info().get("mode") == "claude":
            return
        try:
            name = p.service_for(str(getattr(self.agent.brain, "base_url", "") or getattr(self.agent.brain, "host", "")))
            rows = {r["name"]: r["up"] for r in p.service_status(max_age=0)}
        except Exception:
            return
        if not name or rows.get(name, True) or not any(rows.values()):  # up, unknown, or everything asleep on purpose
            return
        self.add("tool", "My brain had stopped: starting it again", tool="brain")
        try:
            p.wake(only={name})
        except Exception as e:
            log.warning("couldn't restart the brain: %s", e)

    def reminder_list(self) -> list[dict[str, Any]]:
        if not self.clock:
            return []
        import datetime as dt

        from .. import reminders

        return [{"id": r["id"], "when": reminders.say_when(dt.datetime.fromtimestamp(r["at"]), seconds=False),
                 "text": "Your briefing" if r.get("kind") == "briefing" else r["text"],
                 "repeat": r.get("repeat", ""), "timer": bool(r.get("timer"))} for r in self.clock.box.items()]

    def _phone_answering_again(self) -> None:
        """Answering was on when JARVIS last ran: open the line again, with the tunnel's new address."""
        try:
            self.phone.set_answering(True)
        except Exception as e:
            log.warning("couldn't switch phone answering back on: %s", e)
            self.add("jarvis", f"Phone answering couldn't start again: {e}")

    def phone_event(self, event: dict[str, Any]) -> None:
        """A call started, changed or ended. At the end, JARVIS tells you how it went."""
        self.hub.publish(event)
        if not event.get("done"):
            return
        from .. import reminders

        text = event.get("text") or "A call ended."
        self.add("jarvis", text, phone=True)
        self.say(text)

        def note() -> None:  # so "what did they say?" makes sense to the brain next turn
            said = f"(At {time.strftime('%H:%M')} a phone call ended. {text} Full transcript: call_log.)"
            self.agent.last_steps = f"{self.agent.last_steps}\n{said}".strip()

        self.on_worker(note, wait=False)
        (self.notifier or reminders.notify)(self.cfg.get("assistant", {}).get("name", "JARVIS"), text,
                                            silent=not self.speak_enabled)

    def cancel_reminder(self, rid: str) -> bool:
        return bool(self.clock and self.clock.box.cancel_id(str(rid)))

    def defense_watch_on(self) -> bool:
        import platform

        return platform.system() == "Windows" and bool((self.cfg.get("defense") or {}).get("watch", True))

    def defense_alert(self, text: str) -> None:
        """Something new is knocking (tools/defense.py): the chat, a Windows notification, and paired phones."""
        from .. import reminders

        self.add("jarvis", text, alert="defense")
        (self.notifier or reminders.notify)(self.cfg.get("assistant", {}).get("name", "JARVIS"), text.splitlines()[1] if "\n" in text else text,
                                            silent=False)
        tg = self.telegram
        if tg is not None and tg.token():
            for user in tg.users():
                tg.send(user, text + "\nOpen the dashboard: Apps > Defense.")

    def remind(self, r: dict[str, Any]) -> None:
        """A reminder or timer is due: say it, write it in the chat, and show a Windows notification."""
        from .. import reminders

        if r.get("kind") == "briefing":
            from ..tools import briefing

            try:
                text = briefing.compose(self.cfg, self.agent.ctx.data_dir)
            except Exception as e:
                text = f"Your briefing couldn't be put together ({type(e).__name__})."
        else:
            text = reminders.message(r, self.cfg.get("user", {}).get("name", ""))
        self.add("jarvis", text, reminder=True)
        self.say(text)

        def note() -> None:  # so "snooze it" or "what was that?" makes sense to the brain next turn
            said = f"(At {time.strftime('%H:%M')} you said this reminder aloud: {text})"
            self.agent.last_steps = f"{self.agent.last_steps}\n{said}".strip()

        self.on_worker(note, wait=False)
        # Voice replies off (night, a call): the notification comes without its chime too.
        (self.notifier or reminders.notify)(self.cfg.get("assistant", {}).get("name", "JARVIS"), text,
                                            silent=not self.speak_enabled)

    # ---- the agent's own thread -------------------------------------------------
    def _work(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            fn, done = job
            try:
                done["result"] = fn()
            except BaseException as e:  # whatever a job does, the worker must survive it
                done["error"] = e
            finally:
                done["event"].set()

    def on_worker(self, fn: Callable[[], Any], wait: bool = True, timeout: float | None = None) -> Any:
        """Run fn on the agent's thread. With wait, returns what fn returns (or raises what it raised)."""
        if threading.current_thread() is self._worker:
            return fn()
        done: dict[str, Any] = {"event": threading.Event()}
        self._jobs.put((fn, done))
        if not wait:
            return None
        if not done["event"].wait(timeout):
            raise TimeoutError("JARVIS is still busy")
        if "error" in done:
            raise done["error"]
        return done.get("result")

    # ---- live events ---------------------------------------------------------
    def set_state(self, state: str) -> None:
        self.state = state
        self.hub.publish({"type": "state", "state": state})

    def add(self, role: str, text: str, **extra: Any) -> dict[str, Any]:
        item = {"role": role, "text": text, "ts": time.time(), **extra}
        self.transcript.append(item)
        self.hub.publish({"type": "message", **item})
        return item

    def on_tool(self, name: str, summary: str) -> None:
        if self._stop.is_set():  # Stop was pressed: don't start another action
            raise Stopped()
        self.add("tool", summary, tool=name)
        # Remember the start of a real tool JARVIS runs itself (not a dashboard run, which has its own
        # card), so on_tool_done can show it on the Apps view with what it made.
        try:
            if self.tool_for(name) is not None and not getattr(self._job_here, "id", ""):
                self._job_here.brain = {"name": name, "summary": summary, "started": time.time()}
        except Exception:
            pass

    def on_tool_done(self, name: str, summary: str, result: str) -> None:
        """A tool JARVIS ran from voice or chat just finished: put it on the Apps view as its own card,
        with what it made, so he can watch what the tools are doing. Best-effort and swallow-all — a
        hiccup drawing the card must never disturb the actual answer."""
        try:
            from . import apps
            brain = getattr(self._job_here, "brain", None)
            if getattr(self._job_here, "id", "") or not brain or brain.get("name") != name:
                return  # a dashboard run already has a card, or this wasn't a real tool run
            self._job_here.brain = None
            if str(result).startswith(("DENIED", "STOPPED")):
                return  # a refused step isn't something he did
            started = float(brain.get("started", time.time()))
            failed = str(result).startswith(("ERROR", "BLOCKED"))
            files = apps.files_after(self.agent.ctx, started, str(result)) if name in apps.MAKES_FILES else []
            job = {"id": "b" + uuid.uuid4().hex[:9], "tool": name, "app": apps.APP_FOR.get(name, ""),
                   "summary": summary, "state": "failed" if failed else "done", "ts": started,
                   "started": started, "seconds": round(time.time() - started, 1),
                   "result": str(result)[:8000], "image": None, "files": files, "via": "jarvis"}
            with self._jobs_lock:
                self.app_jobs[job["id"]] = job
                while len(self.app_jobs) > 60:
                    self.app_jobs.popitem(last=False)
            self._job_event(job)
        except Exception:
            pass

    # ---- "may I?" ---------------------------------------------------------------
    def confirm(self, summary: str) -> bool:
        """Called by the safety guard. Shows the question on the page and waits for a click.
        No answer within the timeout counts as no."""
        if self._stop.is_set():
            return False
        cid = uuid.uuid4().hex[:10]
        job = self.app_jobs.get(getattr(self._job_here, "id", "") or "")
        entry = {"event": threading.Event(), "allow": False, "summary": summary, "job": job["id"] if job else ""}
        self._pending[cid] = entry
        self.hub.publish({"type": "confirm", "id": cid, "summary": summary, "job": entry["job"]})
        if job:  # started from Apps: the question shows on that run's card too, with Allow and Refuse
            job["ask"] = {"id": cid, "summary": summary}
            self._job_event(job)
        # Only speak the "hold the key and say yes" instruction when he asked by voice (not looking at
        # the screen). On the dashboard or an Apps run he sees the Allow/Refuse card and clicks it, so
        # speaking a voice instruction there just confuses - he clicks Allow and still hears "say yes".
        if self.speak_enabled and self.speaker and self.source == "voice":
            key = str(self.cfg.get("voice", {}).get("push_to_talk_key", "") or "").replace("_", " ")
            how = f"Hold {key} and say yes or no." if key else "Say yes or no."
            self.say(f"May I? {_spoken(summary)}. {how}", wait=False)
        entry["event"].wait(self.confirm_timeout)
        self._pending.pop(cid, None)
        allow = bool(entry["allow"])
        self.hub.publish({"type": "confirm_done", "id": cid, "allow": allow})
        if job and job.get("ask"):
            job["ask"] = None
            self._job_event(job)
        return allow

    def answer_confirm(self, cid: str, allow: bool) -> bool:
        entry = self._pending.get(cid)
        if not entry:
            return False
        entry["allow"] = bool(allow)
        entry["event"].set()
        return True

    def pending(self) -> list[dict[str, str]]:
        return [{"id": k, "summary": v["summary"], "job": v.get("job", "")} for k, v in list(self._pending.items())]

    # ---- talking -----------------------------------------------------------------
    def say(self, text: str, wait: bool = False) -> None:
        if not (self.speak_enabled and self.speaker and text):
            return
        turn = self._speech_turn

        def run() -> None:
            with self._say_lock:
                if turn != self._speech_turn:
                    return  # the user started talking before this was said
                self.set_state("speaking")
                try:
                    self._speak(text, turn)
                except Exception as e:  # a sound problem must never break the conversation
                    self.voice_note = f"speech failed: {e}"
                finally:
                    self.set_state("thinking" if self._chat_lock.locked() else "idle")

        if wait:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()

    def _speak(self, text: str, turn: int) -> None:
        """Say the first sentence as soon as it is ready, and prepare each next piece while the
        one before it plays. Stops between and during pieces when hush() is called."""
        sp = self.speaker
        if not all(hasattr(sp, f) for f in ("synth", "play", "wait")):
            sp.speak(text)
            return
        for part in _chunks(text):
            if turn != self._speech_turn:
                return
            audio, rate = sp.synth(part)
            if turn != self._speech_turn:
                return
            sp.wait()  # the first sentence may still be playing
            if turn != self._speech_turn:
                return
            sp.play(audio, rate)
        sp.wait()

    def hush(self) -> None:
        """The user started talking: stop speaking at once, and drop anything not said yet."""
        self._speech_turn += 1
        if self.speaker and hasattr(self.speaker, "hush"):
            try:
                self.speaker.hush()
            except Exception:
                pass

    def chat(self, text: str, source: str = "text", wait: bool = True, interrupt: bool = False,
             image: dict[str, Any] | None = None) -> dict[str, Any]:
        """Hand a request to JARVIS. One at a time: a second request while he is working gets "busy",
        unless `interrupt` is set (the user spoke again): then the running one is stopped first.
        While he waits for a "may I?", a plain yes or no (said or typed) answers it instead.
        image: a photo the user attached in chat (picture() dict), shown to the brain if it can see."""
        text = (text or "").strip()
        if not text and not image:
            return {"error": "empty"}
        if not text and image:
            text = "Look at this photo."
        verdict = yes_or_no(text) if self._pending else None
        if verdict is not None:
            cid = next(iter(self._pending), None)
            if cid and self.answer_confirm(cid, verdict):
                self.add("user", text, source=source)
                return {"answered": verdict}
        if not self._chat_lock.acquire(blocking=False):
            if not interrupt:
                return {"error": "busy"}
            self.stop()  # takes effect before its next action, or as soon as the model answers
            if not self._chat_lock.acquire(timeout=90):
                return {"error": "busy"}
        self._stop.clear()
        result = self.on_worker(lambda: self._answer(text, source, image), wait=wait)
        return result if wait else {"ok": True}

    def chat_async(self, text: str, source: str = "text",
                   image: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.chat(text, source, wait=False, image=image)

    def _answer(self, text: str, source: str, image: dict[str, Any] | None = None) -> dict[str, Any]:
        """Runs on the agent's thread, with the chat lock held; releases it when done."""
        self.source = source
        try:
            # Mark that a photo came with this message (a thumbnail, not the whole image), so the
            # chat shows a paperclip without pushing multi-MB base64 back through the hub/transcript.
            self.add("user", text, source=source, **({"photo": True} if image else {}))
            cmd, _, rest = text.partition(" ")
            if cmd == "/remember" and rest.strip():
                self.agent.memory.remember(rest.strip())
                self.add("jarvis", "Saved to memory.")
                return {"answer": "Saved to memory."}
            if cmd == "/new":
                self.agent.reset()
                self.add("jarvis", "Conversation saved to memory. Fresh start.")
                return {"answer": "Fresh start."}
            if cmd == "/brain":
                try:
                    info = self.agent.brain_command(rest)
                    msg = f"Brain: {info['mode']}. Cloud model: {info['cloud']['label']}" + (
                        "." if info["cloud"]["ready"] else ", not connected yet.")
                except ValueError as e:
                    msg = str(e)
                self.hub.publish({"type": "brain", **self.agent.brain_info()})
                self.add("jarvis", msg)
                return {"answer": msg}
            use_cloud = cmd == "/cloud" and bool(rest.strip())
            self.set_state("thinking")
            if not use_cloud:
                self._heal_brain()
            started = time.time()
            stopped = False
            try:
                answer = self.agent.ask(rest.strip() if use_cloud else text, use_cloud=use_cloud, image=image)
            except Stopped:
                stopped = True
                answer = self._after_stop(text)
            except Exception as e:
                answer = f"Something went wrong: {type(e).__name__}: {e}"
            self.last_seconds = round(time.time() - started, 1)
            m = getattr(self.agent, "last_meter", None) or {}
            meter = {"tokens": int(m.get("in", 0)) + int(m.get("out", 0)) + int(m.get("cache_read", 0)) + int(m.get("cache_write", 0)),
                     "cost": m.get("cost", 0), "rounds": m.get("rounds", 0)} if m else None
            self.add("jarvis", answer, seconds=self.last_seconds, by=self.agent.answered_by, meter=meter)
            if not stopped and not self._stop.is_set() and source != "telegram":  # a newer question waits, or he's away
                self.say(answer, wait=False)
            return {"answer": answer, "seconds": self.last_seconds, "stopped": stopped}
        finally:
            self.source = ""
            self._last_active = time.time()
            self._stop.clear()
            self._chat_lock.release()
            if self.state == "thinking":
                self.set_state("idle")

    def stop(self) -> bool:
        """Stop the current request before its next action. Returns False when nothing is running."""
        if not self._chat_lock.locked():
            return False
        self._stop.set()
        for cid in list(self._pending):  # a waiting "may I?" counts as refused
            self.answer_confirm(cid, False)
        self.hub.publish({"type": "stopping"})
        return True

    def _after_stop(self, text: str) -> str:
        """The turn was cut off between a tool call and its result. Replace it in the model's
        history with a short, well-formed record so the next request starts clean."""
        history = self.agent.history
        for i in range(len(history) - 1, -1, -1):
            if history[i].get("role") == "user":
                # Keep a short record of the steps, so JARVIS can still say what it did.
                self.agent.last_steps = steps_summary(history[i + 1:], stopped=True)
                del history[i + 1:]
                break
        answer = "Stopped."
        history.append({"role": "assistant", "content": "(I stopped there because the user pressed Stop.)"})
        try:
            self.agent.memory.record("assistant", answer)
        except Exception:
            pass
        return answer

    def new_conversation(self) -> dict[str, Any]:
        """Save the conversation to memory and start a fresh one."""
        if not self._chat_lock.acquire(blocking=False):
            return {"error": "busy"}

        def run() -> dict[str, Any]:
            try:
                self.agent.reset()
                self.transcript.clear()
                self.hub.publish({"type": "cleared"})
                return {"ok": True}
            finally:
                self._chat_lock.release()

        return self.on_worker(run)

    def adopt_memory(self, new) -> None:
        """The real memory store came up after JARVIS had already started on the stand-in one:
        hand over what was said meanwhile and switch to it. Waits its turn behind a running request."""

        def run() -> None:
            old = self.agent.memory
            if new is old:
                return
            carried = old.since(self.started) if hasattr(old, "since") else []
            for kind, role, text in carried:
                try:
                    if kind == "fact":
                        new.remember(text)
                    else:
                        new.record(role, text)
                except Exception:
                    pass  # a lost line of small talk must not block the switch
            self._hold_commits(new)
            self.agent.memory = new
            self.agent.ctx.memory = new
            self._rewarm = True  # it may still be learning from the last session: warm again after
            try:
                old.close()
            except Exception:
                pass
            self.set_memory_note("")

        self.on_worker(run)

    def settle_memory(self, timeout: float = 6.0) -> None:
        """Before the memory server is stopped: hand it the conversation so far and give it a
        moment to learn from it. The wait is short on purpose: OpenViking keeps its work queue on
        disk and finishes after its next start (checked on a live server by stopping it 0.4 s
        after a commit), so Sleep should not keep the graphics card waiting. Never raises."""

        def run() -> None:
            memory = self.agent.memory
            try:
                memory.commit()
                settle = getattr(memory, "settle", None)
                if settle:
                    settle(timeout)
            except Exception:
                pass

        try:
            self.on_worker(run, timeout=timeout + 20)
        except Exception:
            pass

    def set_memory_note(self, note: str, warn: bool = False) -> None:
        self.memory_note, self.memory_warn = note, warn
        self.hub.publish({"type": "memory", "name": getattr(self.agent.memory, "name", ""), "note": note, "warn": warn})

    def close(self, timeout: float = 15.0) -> None:
        """Shut down cleanly: stop the current request, close JARVIS's browser window from the
        thread that opened it, and let the memory save."""
        if self._closed:
            return
        self._closed = True
        if self.clock:
            self.clock.stop()
        if self.docs is not None:
            self.docs.stop()
        if self.telegram is not None:
            self.telegram.stop()
        if self.phone is not None:
            self.phone.stop()
        self.stop()

        def run() -> None:
            try:
                from ..tools.browser import BROWSER  # only present when the browser tools are installed
            except Exception:
                BROWSER = None
            if BROWSER is not None:
                try:
                    BROWSER.close()
                except Exception:
                    pass
            try:
                self.agent.memory.close()
            except Exception:
                pass

        try:
            self.on_worker(run, timeout=timeout)
        except Exception:
            pass
        self._jobs.put(None)

    # ---- the Apps view: tools run from a form ----------------------------------------
    def tool_for(self, name: str):
        from .apps import HIDDEN_TOOLS

        if name in HIDDEN_TOOLS:
            return None
        return self.agent.registry.get(name) or self.extra_tools.get(name)

    @staticmethod
    def _clean_args(tool, args: dict[str, Any]) -> dict[str, Any]:
        """Form values as the tool expects them: empty fields left out, numbers and yes/no as such."""
        props = (tool.parameters or {}).get("properties") or {}
        out: dict[str, Any] = {}
        for k, v in (args or {}).items():
            if v is None or v == "" or v == []:
                continue
            kind = (props.get(k) or {}).get("type")
            try:
                if kind == "integer" and not isinstance(v, bool):
                    v = int(float(v))
                elif kind == "number" and not isinstance(v, bool):
                    v = float(v)
                elif kind == "boolean" and isinstance(v, str):
                    v = v.strip().lower() in ("1", "true", "yes", "on")
            except (TypeError, ValueError):
                pass  # the tool says what's wrong with it
            out[str(k)] = v
        return out

    def _public_job(self, job: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in job.items() if not k.startswith("_")}

    def _job_event(self, job: dict[str, Any]) -> None:
        self.hub.publish({"type": "job", **self._public_job(job)})

    def run_job(self, name: str, args: dict[str, Any] | None = None, app: str = "", wait: float = 0.0) -> dict[str, Any]:
        """Run one tool for the Apps view, through the safety guard like any of JARVIS's own steps.
        Quick ones (open a program, a sum) start at once; the rest wait their turn on JARVIS's thread.
        With wait, returns the finished job when it ends within that many seconds."""
        from . import apps

        tool = self.tool_for(name)
        if tool is None:
            return {"error": f"There is no tool called {name}."}
        if not isinstance(args, dict):
            return {"error": "The tool's details must be a set of named values."}
        args = self._clean_args(tool, args)
        job = {"id": uuid.uuid4().hex[:10], "tool": name, "app": str(app or "")[:40], "summary": tool.summary(args),
               "state": "queued", "ts": time.time(), "seconds": None, "result": "", "image": None, "files": [],
               "_done": threading.Event()}
        with self._jobs_lock:
            self.app_jobs[job["id"]] = job
            while len(self.app_jobs) > 60:
                self.app_jobs.popitem(last=False)
            for old in list(self.app_jobs.values())[:-8]:  # pictures only for the latest few
                old["image"] = None
        self._job_event(job)

        def run() -> None:
            if job["state"] == "cancelled":
                job["_done"].set()
                return
            job["state"], job["started"] = "running", time.time()
            self._job_event(job)
            with self._jobs_lock:
                self.jobs_running += 1
            on_worker = threading.current_thread() is self._worker
            ctx, before = self.agent.ctx, self.agent.ctx.request
            if on_worker:
                ctx.image = None
                # What he typed into the form is his own words (a standing rule is saved only from those).
                ctx.request = " ".join(str(v) for v in args.values() if isinstance(v, (str, int, float)))
            self._job_here.id = job["id"]
            try:
                result = self.agent.guard.run(tool, args)
            except Exception as e:  # the guard logs and catches tool errors; this is the guard itself failing
                result = f"ERROR: {type(e).__name__}: {e}"
            finally:
                self._job_here.id = ""
                job["ask"] = None
                if on_worker:
                    ctx.request = before
                with self._jobs_lock:
                    self.jobs_running -= 1
            pic = None
            if on_worker:
                pic, self.agent.ctx.image = self.agent.ctx.image, None
            if job.get("_cancel") and not self._chat_lock.locked():
                self._stop.clear()
            failed = str(result).startswith(("ERROR", "BLOCKED", "DENIED"))
            job.update(state="failed" if failed else "done", result=str(result)[:8000],
                       seconds=round(time.time() - job["started"], 1),
                       files=apps.files_after(self.agent.ctx, job["started"], str(result)))
            if pic and pic.get("data"):
                job["image"] = f"data:{pic.get('media_type', 'image/jpeg')};base64,{pic['data']}"
            self._job_event(job)
            job["_done"].set()
            if not str(result).startswith("DENIED"):
                note = apps.note_for_brain(job["summary"], result)

                def tell() -> None:
                    self.agent.last_steps = f"{self.agent.last_steps}\n{note}".strip()[-3000:]

                self.on_worker(tell, wait=False)

        if name in apps.INSTANT:
            threading.Thread(target=run, name=f"app-{name}", daemon=True).start()
        else:
            self.on_worker(run, wait=False)
        if wait > 0:
            job["_done"].wait(wait)
        return self._public_job(job)

    def cancel_job(self, jid: str) -> bool:
        """Cancel a job that hasn't started, or ask a running one to stop (long ones check often)."""
        job = self.app_jobs.get(str(jid))
        if not job or job["state"] not in ("queued", "running"):
            return False
        if job["state"] == "queued":
            job["state"] = "cancelled"
            self._job_event(job)
            return True
        job["_cancel"] = True
        self._stop.set()  # the tool sees ctx.stopped(); a "may I?" it waits on counts as no
        for cid in list(self._pending):
            self.answer_confirm(cid, False)
        return True

    def job_list(self) -> list[dict[str, Any]]:
        with self._jobs_lock:
            return [self._public_job(j) for j in reversed(self.app_jobs.values())]

    # ---- read-only views -------------------------------------------------------
    def actions(self, n: int = 60) -> list[dict[str, Any]]:
        path = self.agent.guard.log_path
        if not path.exists():
            return []
        rows = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]:
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            rows.append({
                "ts": e.get("ts", ""), "tool": e.get("tool", ""), "decision": e.get("decision", ""),
                "summary": str(e.get("summary", "")).splitlines()[0][:200] if e.get("summary") else "",
                "error": bool(e.get("error")),
            })
        return rows[::-1]

    def memories(self, query: str, limit: int = 12) -> list[str]:
        """Search memory. With no query, show what is stored, newest first."""
        memory = self.agent.memory
        try:
            if query:
                return memory.recall(query, limit=limit)
            recent = getattr(memory, "recent", None)
            found = recent(limit) if recent else []
            # A store without recent(), or with nothing to list yet: fall back to a broad search.
            return found or memory.recall("the user's preferences, habits, plans and facts", limit=limit)
        except Exception as e:
            return [f"(memory search failed: {e})"]

    def snapshot(self) -> dict[str, Any]:
        brain = self.agent.brain
        return {
            "user": self.cfg.get("user", {}).get("name", ""),
            "assistant": self.cfg.get("assistant", {}).get("name", "JARVIS"),
            "brain": {"engine": getattr(brain, "name", ""), "model": getattr(brain, "model", ""),
                      **self.agent.brain_info()},
            "memory": getattr(self.agent.memory, "name", ""),
            "state": self.state,
            "transcript": list(self.transcript),
            "pending": self.pending(),
            "speak": self.speak_enabled,
            "voice_ready": self.voice_ready,
            "voice_note": self.voice_note,
            "ptt_key": self.cfg.get("voice", {}).get("push_to_talk_key", ""),
            "started": self.started,
            "browser": self.agent.registry.get("browser_open") is not None,
        }

