"""Text to speech, on this PC, on the processor (the graphics card stays free for the brain).

Two engines with the same interface (synth / play / wait / hush / speak):
  kokoro - Kokoro-82M, natural-sounding (default voice bm_daniel, British male). About 0.45 s to
           prepare a short sentence on an i5-12400F.
  piper  - Piper, very fast but more robotic. Used when Kokoro's files are missing.
"""

from __future__ import annotations

import io
import re
import wave
from pathlib import Path

import numpy as np


def _clean(text: str) -> str:
    text = re.sub(r"```.*?```", " (code shown on screen) ", text, flags=re.S)
    text = re.sub(r"[*_#`>|]", "", text)
    return re.sub(r"\s+", " ", text).strip()


class Speaker:
    """Playing, waiting and stopping are the same for every engine."""

    device = None
    note = ""  # why this isn't the configured voice, if it isn't

    def synth(self, text: str) -> tuple[np.ndarray, int]:
        raise NotImplementedError

    def play(self, audio: np.ndarray, rate: int) -> None:
        """Start playing (returns at once). Stop it early with hush()."""
        import sounddevice as sd

        if len(audio):
            sd.play(audio, rate, device=self.device)

    @staticmethod
    def wait() -> None:
        import sounddevice as sd

        sd.wait()

    @staticmethod
    def hush() -> None:
        """Stop talking now."""
        import sounddevice as sd

        sd.stop()

    def speak(self, text: str) -> None:
        audio, rate = self.synth(text)
        self.play(audio, rate)
        self.wait()


class PiperTTS(Speaker):
    name = "piper"

    def __init__(self, voice: str = "en_GB-alan-medium", voices_dir: str | Path = "voices", use_cuda: bool = False,
                 device: str | int | None = None):
        from .audio import pick_device

        self.device = pick_device(device, "output")
        try:
            from piper_tts import PiperVoice
        except ImportError:  # piper-tts < 1.9
            from piper import PiperVoice

        model = Path(voices_dir) / f"{voice}.onnx"
        if not model.exists():
            raise FileNotFoundError(
                f"Voice not found: {model}. Download it with:\n"
                f"  python -m piper_tts.download_voices {voice} --data-dir {voices_dir}"
            )
        self.voice = PiperVoice.load(str(model), use_cuda=use_cuda)

    def synth(self, text: str) -> tuple[np.ndarray, int]:
        """The spoken audio for `text` (empty when there is nothing to say)."""
        text = _clean(text)
        if not text:
            return np.zeros(0, dtype=np.int16), 22050
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            self.voice.synthesize_wav(text, wf)
        buf.seek(0)
        with wave.open(buf, "rb") as wf:
            return np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16), wf.getframerate()


class KokoroTTS(Speaker):
    """Kokoro-82M through kokoro-onnx (weights Apache 2.0). Files in the voices folder:
    kokoro-v1.0.fp16.onnx and voices-v1.0.bin, from the kokoro-onnx releases on GitHub."""

    name = "kokoro"

    def __init__(self, voice: str = "bm_daniel", voices_dir: str | Path = "voices",
                 model: str = "kokoro-v1.0.fp16.onnx", voices: str = "voices-v1.0.bin", lang: str = "en-gb",
                 speed: float = 1.0, gain: float = 2.0, device: str | int | None = None, engine=None):
        from .audio import pick_device

        self.device = pick_device(device, "output") if engine is None else device
        self.voice, self.lang, self.speed, self.gain = voice, lang, float(speed), float(gain)
        if engine is None:
            model_path, voices_path = Path(voices_dir) / model, Path(voices_dir) / voices
            missing = [str(f) for f in (model_path, voices_path) if not f.exists()]
            if missing:
                raise FileNotFoundError(f"Kokoro voice files not found: {', '.join(missing)}")
            try:
                import onnxruntime

                onnxruntime.set_default_logger_severity(3)  # the fp16 model prints harmless warnings otherwise
            except Exception:
                pass
            from kokoro_onnx import Kokoro

            engine = Kokoro(str(model_path), str(voices_path))
        self.engine = engine
        self.synth("Ready.")  # the first call is slow: get it out of the way while loading

    def synth(self, text: str) -> tuple[np.ndarray, int]:
        text = _clean(text)
        if not text:
            return np.zeros(0, dtype=np.float32), 24000
        audio, rate = self.engine.create(text, voice=self.voice, speed=self.speed, lang=self.lang)
        # Kokoro is quiet (peaks near 0.5): bring it to the loudness of the samples he picked from.
        audio = np.asarray(audio, dtype=np.float32) * self.gain
        peak = float(np.abs(audio).max()) if audio.size else 0.0
        if peak > 1.0:  # turn this piece down a little rather than clip it (clipping crackles)
            audio = audio / peak
        return audio.astype(np.float32), int(rate)


def build_speaker(tts: dict, voices_dir: Path, device: str | int | None = None) -> tuple[Speaker, str]:
    """The configured voice, or Piper when Kokoro can't load. Returns (speaker, note for the user)."""
    note = ""
    if tts.get("engine", "kokoro") == "kokoro":
        try:
            return KokoroTTS(tts.get("kokoro_voice", "bm_daniel"), voices_dir, tts.get("kokoro_model", "kokoro-v1.0.fp16.onnx"),
                             tts.get("kokoro_voices", "voices-v1.0.bin"), tts.get("kokoro_lang", "en-gb"),
                             tts.get("speed", 1.0), tts.get("kokoro_gain", 2.0), device=device), ""
        except Exception as e:  # missing files or package: the old voice still works
            note = f"Kokoro voice unavailable ({type(e).__name__}: {e}); using Piper"
    speaker = PiperTTS(tts.get("voice", "en_GB-alan-medium"), voices_dir, tts.get("use_cuda", False), device=device)
    speaker.note = note
    return speaker, note
