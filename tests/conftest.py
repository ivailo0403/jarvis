"""Shared test settings."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_real_jarvis_eye(monkeypatch):
    """A jarvis-eye folder next to this repository (as on the PC) must never be started or connected by a test."""
    from jarvis.tools import eye

    monkeypatch.setattr(eye, "AUTO_FIND", False)
