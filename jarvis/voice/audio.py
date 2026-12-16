"""Microphone capture: push-to-talk and speech-until-silence recording (16 kHz mono)."""

from __future__ import annotations

import queue
import time

import numpy as np

RATE = 16_000
BLOCK = 1280  # 80 ms, what openWakeWord wants


def _stream(q: "queue.Queue[np.ndarray]"):
    import sounddevice as sd

    def cb(indata, frames, t, status):
        q.put(indata[:, 0].copy())

    return sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=BLOCK, callback=cb)


def record_while_held(key: str, max_seconds: float = 60) -> np.ndarray:
    """Record while `key` is held down (needs the `keyboard` package; Windows works without admin)."""
    import keyboard

    q: queue.Queue = queue.Queue()
    chunks = []
    with _stream(q):
        start = time.time()
        while keyboard.is_pressed(key) and time.time() - start < max_seconds:
            try:
                chunks.append(q.get(timeout=0.2))
            except queue.Empty:
                pass
        while not q.empty():
            chunks.append(q.get())
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)


def record_until_enter() -> np.ndarray:
    """Fallback push-to-talk: recording runs until you press Enter."""
    q: queue.Queue = queue.Queue()
    with _stream(q):
        input("  (recording... press Enter to stop) ")
    chunks = []
    while not q.empty():
        chunks.append(q.get())
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)


def record_until_silence(q: "queue.Queue[np.ndarray]", silence_s: float = 1.0, max_s: float = 20,
                         threshold: float = 500.0) -> np.ndarray:
    """Read from an already-open stream until the speaker goes quiet (simple energy check)."""
    chunks, quiet, spoke = [], 0.0, False
    start = time.time()
    while time.time() - start < max_s:
        c = q.get()
        chunks.append(c)
        loud = float(np.sqrt(np.mean(c.astype(np.float32) ** 2))) > threshold
        spoke = spoke or loud
        quiet = 0.0 if loud else quiet + len(c) / RATE
        if spoke and quiet >= silence_s:
            break
    return np.concatenate(chunks)


def to_float(audio: np.ndarray) -> np.ndarray:
    return audio.astype(np.float32) / 32768.0
