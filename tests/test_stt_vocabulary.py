"""Whisper is given a vocabulary so it stops mangling names (ACME_FiberNet -> "Acne Fibernet").

faster-whisper isn't installed in the test environment, so a fake stands in and records what
`transcribe` was called with.
"""

from __future__ import annotations

import sys
import types

import numpy as np
import pytest

from jarvis.config import DEFAULTS
from jarvis.voice.stt import build_vocabulary


def test_vocabulary_includes_config_words_names_and_domain_terms():
    cfg = {"assistant": {"name": "JARVIS"}, "user": {"name": "Ivaylo"},
           "voice": {"stt": {"vocabulary": ["ACME_FiberNet", "Reykjavik"]}}}
    vocab = build_vocabulary(cfg)
    assert "ACME_FiberNet" in vocab and "Reykjavik" in vocab  # the user's own words
    assert "Ivaylo" in vocab and "Blender" in vocab and "aircrack-ng" in vocab
    assert vocab.lower().count("jarvis") == 1  # assistant name and the built-in term are deduped


def test_words_heard_wrong_on_the_pc_are_built_in():
    terms = build_vocabulary(DEFAULTS).split(", ")  # "CAD" came out as "SAD", "authorize" as "alt-rise"
    assert "CAD" in terms and "authorize" in terms


def test_a_string_vocabulary_is_accepted():
    assert "MyNet" in build_vocabulary({"voice": {"stt": {"vocabulary": "MyNet"}}})


def test_empty_when_nothing_configured_still_has_domain_terms():
    assert "Blender" in build_vocabulary(DEFAULTS)


def _fake_faster_whisper(records, takes_hotwords=True):
    mod = types.ModuleType("faster_whisper")

    class FakeModel:
        def __init__(self, *a, **k):
            pass

        def transcribe(self, audio, language=None, vad_filter=True, beam_size=5, hotwords=None,
                       initial_prompt=None):
            records.append({"hotwords": hotwords, "initial_prompt": initial_prompt})
            seg = types.SimpleNamespace(text=" hello ")
            return [seg], None

    if not takes_hotwords:
        def transcribe(self, audio, language=None, vad_filter=True, beam_size=5, initial_prompt=None):
            records.append({"initial_prompt": initial_prompt})
            return [types.SimpleNamespace(text="hello")], None

        FakeModel.transcribe = transcribe
    mod.WhisperModel = FakeModel
    return mod


def test_hotwords_reach_transcribe(monkeypatch):
    records: list[dict] = []
    monkeypatch.setitem(sys.modules, "faster_whisper", _fake_faster_whisper(records))
    from jarvis.voice.stt import WhisperSTT

    ears = WhisperSTT("small", "cpu", "en", hotwords="ACME_FiberNet, Blender")
    assert ears.transcribe(np.ones(16_000, dtype=np.float32)) == "hello"
    assert records[0]["hotwords"] == "ACME_FiberNet, Blender" and records[0]["initial_prompt"] is None


def test_falls_back_to_initial_prompt_on_older_faster_whisper(monkeypatch):
    records: list[dict] = []
    monkeypatch.setitem(sys.modules, "faster_whisper", _fake_faster_whisper(records, takes_hotwords=False))
    from jarvis.voice.stt import WhisperSTT

    ears = WhisperSTT("small", "cpu", "en", hotwords="ACME_FiberNet")
    ears.transcribe(np.ones(16_000, dtype=np.float32))
    assert records[0]["initial_prompt"] == "ACME_FiberNet"


def test_short_audio_is_ignored(monkeypatch):
    records: list[dict] = []
    monkeypatch.setitem(sys.modules, "faster_whisper", _fake_faster_whisper(records))
    from jarvis.voice.stt import WhisperSTT

    ears = WhisperSTT("small", "cpu", "en", hotwords="x")
    assert ears.transcribe(np.ones(100, dtype=np.float32)) == "" and records == []
