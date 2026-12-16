"""Text to speech with Piper (fast, local, runs fine on CPU)."""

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


class PiperTTS:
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
