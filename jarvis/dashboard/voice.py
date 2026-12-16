"""Voice for the dashboard: loads the ears and the voice in the background, listens for the
push-to-talk key anywhere in Windows, and records for the page's microphone button."""

from __future__ import annotations

import threading

from .core import Core


class Recorder:
    """Start/stop microphone recording (for the page's hold-to-talk button)."""

    def __init__(self) -> None:
        self._stream = None
        self._chunks: list = []
        self._lock = threading.Lock()

    @property
    def recording(self) -> bool:
        return self._stream is not None

    def start(self) -> None:
        import sounddevice as sd

        from ..voice import audio

        with self._lock:
            if self._stream is not None:
                return
            self._chunks = []
            self._stream = sd.InputStream(
                samplerate=audio.RATE, channels=1, dtype="int16", blocksize=audio.BLOCK,
                device=audio._input_device, callback=lambda data, *_: self._chunks.append(data[:, 0].copy()),
            )
            self._stream.start()

    def stop(self):
        import numpy as np

        with self._lock:
            stream, self._stream = self._stream, None
            if stream is None:
                return np.zeros(0, dtype=np.int16)
            stream.stop()
            stream.close()
            return np.concatenate(self._chunks) if self._chunks else np.zeros(0, dtype=np.int16)


class Voice:
    def __init__(self, core: Core) -> None:
        self.core = core
        self.ears = None
        self.recorder = Recorder()

    def load_in_background(self) -> None:
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self) -> None:
        core = self.core
        try:
            from ..__main__ import load_voice  # one place decides models and sound devices

            self.ears, mouth = load_voice(core.cfg, need_ears=True)
            core.speaker = mouth
            core.voice_ready = True
            core.voice_note = (getattr(mouth, "note", "") or "") if mouth else "voice output is off"
        except Exception as e:
            core.voice_note = f"voice unavailable: {type(e).__name__}: {e}"
        core.hub.publish({"type": "voice", "ready": core.voice_ready, "note": core.voice_note})
        if core.voice_ready:
            threading.Thread(target=self._hotkey_loop, daemon=True).start()

    # ---- page microphone button ---------------------------------------------------
    def listen_start(self) -> bool:
        if not self.core.voice_ready:
            return False
        self.core.hush()  # the user is talking: stop talking over them
        self.recorder.start()
        self.core.set_state("listening")
        return True

    def listen_stop(self) -> None:
        audio = self.recorder.stop()
        self.core.set_state("thinking" if self.core._chat_lock.locked() else "idle")
        threading.Thread(target=self._hear, args=(audio,), daemon=True).start()

    def _hear(self, audio) -> None:
        try:
            text = self.ears.transcribe(audio) if self.ears else ""
        except Exception as e:
            self.core.add("tool", f"Couldn't understand the audio: {e}")
            return
        if text:
            self.core.chat(text, source="voice", interrupt=True)  # a new question replaces one still running
        else:
            self.core.hub.publish({"type": "heard_nothing"})

    # ---- push-to-talk key, works in any window --------------------------------------
    def _hotkey_loop(self) -> None:
        try:
            import keyboard

            from ..voice.audio import record_while_held
        except Exception as e:
            self.core.voice_note = f"push-to-talk key unavailable: {e}"
            return
        key = self.core.cfg.get("voice", {}).get("push_to_talk_key", "right ctrl")
        while True:
            try:
                keyboard.wait(key)
                if self.recorder.recording:
                    continue
                self.core.hush()
                self.core.set_state("listening")
                audio = record_while_held(key)
                self.core.set_state("thinking" if self.core._chat_lock.locked() else "idle")
                # Off this thread, so the key keeps working while JARVIS answers (to interrupt it).
                threading.Thread(target=self._hear, args=(audio,), daemon=True).start()
            except Exception as e:
                self.core.voice_note = f"push-to-talk stopped: {e}"
                self.core.hub.publish({"type": "voice", "ready": True, "note": self.core.voice_note})
                return
