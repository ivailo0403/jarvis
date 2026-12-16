"""Wake word ("Hey Jarvis") with openWakeWord. Experimental in v1."""

from __future__ import annotations

import queue
from typing import Callable

import numpy as np

from .audio import BLOCK, RATE, _stream, record_until_silence


class WakeListener:
    def __init__(self, model: str = "hey_jarvis", threshold: float = 0.5):
        from openwakeword.model import Model
        from openwakeword.utils import download_models

        # tflite isn't available on Windows, so use the ONNX build of the models.
        download_models([model])
        self.model = Model(wakeword_models=[model], inference_framework="onnx")
        self.name = model
        self.threshold = threshold

    def loop(self, on_command: Callable[[np.ndarray], bool]) -> None:
        """Listen forever. On the wake word, record the command and hand it over.
        `on_command` returns False to stop listening."""
        q: queue.Queue = queue.Queue()
        with _stream(q):
            while True:
                chunk = q.get()
                scores = self.model.predict(chunk)
                if max(scores.values(), default=0) >= self.threshold:
                    self.model.reset()
                    audio = record_until_silence(q)
                    if not on_command(audio):
                        return
                    while not q.empty():  # drop audio captured while JARVIS was talking
                        q.get()


__all__ = ["WakeListener", "RATE", "BLOCK"]
