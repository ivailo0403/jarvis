"""Speech to text with faster-whisper (runs on your GPU if CUDA is available)."""

from __future__ import annotations

import numpy as np

from .audio import to_float


class WhisperSTT:
    def __init__(self, model: str = "large-v3-turbo", device: str = "auto", language: str | None = "en"):
        from faster_whisper import WhisperModel

        if device == "auto":
            try:
                import ctranslate2

                device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:
                device = "cpu"
        compute = "float16" if device == "cuda" else "int8"
        if device == "cpu" and model.startswith("large"):
            model = "small"  # large models are too slow on CPU for live use
        self.model = WhisperModel(model, device=device, compute_type=compute)
        self.language = language or None
        self.device = device

    def transcribe(self, audio: np.ndarray) -> str:
        if audio.size < 16_000 * 0.3:
            return ""
        segments, _ = self.model.transcribe(to_float(audio), language=self.language, vad_filter=True, beam_size=5)
        return " ".join(s.text.strip() for s in segments).strip()
