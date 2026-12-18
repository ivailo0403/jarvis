"""Speech to text with faster-whisper (runs on your GPU if CUDA is available).

Whisper guesses from sound alone, so it mangles names it has never heard: a WiFi SSID
(ACME_FiberNet became "Acne Fibernet"), a contact, a street, or JARVIS's own tool and
app words. faster-whisper can be told those words up front: `hotwords` boosts them during
decoding, and older builds take an `initial_prompt` instead. build_vocabulary() assembles the
list from config (voice.stt.vocabulary), the assistant and user names, and a built-in set of
domain terms; load_voice passes it in. Add your own words under voice.stt.vocabulary.
"""

from __future__ import annotations

import inspect

import numpy as np

from .audio import to_float

# Words JARVIS uses that Whisper has no reason to know - its own capabilities, the programs it
# drives, and security/CAD terms it hears on this PC. Kept short; the user's own words (networks,
# contacts, places) come from config.
DOMAIN_TERMS = (
    "JARVIS", "Blender", "FreeCAD", "OpenSCAD", "Kokoro", "Piper", "Whisper", "Telegram", "Odoo",
    "WooCommerce", "Shopify", "nmap", "airodump-ng", "aircrack-ng", "Kali", "Metasploit", "Ghidra",
    "screenshot", "workspace", "STL", "GLB", "bounding box", "render", "backtest", "handshake", "SSID", "VAT",
    # Heard wrong on the home PC, more than once each: "CAD" as "SAD" and "the C.A.D.", and "authorize" as
    # "alt-rise" and "old rice". Only words with that kind of evidence belong here: every hint also
    # nudges ordinary speech a little towards itself.
    "CAD", "authorize",
)


def build_vocabulary(cfg: dict) -> str:
    """The spoken-term hint for Whisper, from config plus built-ins. Returns a comma-separated string
    ('' if there is nothing to add)."""
    words: list[str] = []
    who = cfg.get("assistant", {}).get("name"), cfg.get("user", {}).get("name")
    words += [w for w in who if w]
    extra = ((cfg.get("voice") or {}).get("stt") or {}).get("vocabulary") or []
    if isinstance(extra, str):
        extra = [extra]
    words += [str(w).strip() for w in extra if str(w).strip()]
    words += list(DOMAIN_TERMS)
    seen, out = set(), []
    for w in words:  # keep order, drop duplicates (case-insensitive)
        if w.lower() not in seen:
            seen.add(w.lower())
            out.append(w)
    return ", ".join(out)


class WhisperSTT:
    def __init__(self, model: str = "large-v3-turbo", device: str = "auto", language: str | None = "en",
                 hotwords: str = ""):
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
        self.hotwords = (hotwords or "").strip()
        # faster-whisper >=1.0.2 boosts `hotwords`; older builds only take an `initial_prompt`.
        self._takes_hotwords = "hotwords" in inspect.signature(self.model.transcribe).parameters

    def transcribe(self, audio: np.ndarray) -> str:
        if audio.size < 16_000 * 0.3:
            return ""
        extra: dict[str, str] = {}
        if self.hotwords:
            if self._takes_hotwords:
                extra["hotwords"] = self.hotwords
            else:
                extra["initial_prompt"] = self.hotwords
        segments, _ = self.model.transcribe(to_float(audio), language=self.language, vad_filter=True,
                                            beam_size=5, **extra)
        return " ".join(s.text.strip() for s in segments).strip()
