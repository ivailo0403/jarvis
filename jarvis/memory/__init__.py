from __future__ import annotations

import logging
import os

from .base import Memory
from .local import LocalMemory

log = logging.getLogger(__name__)


def build_memory(cfg: dict, data_dir) -> Memory:
    """OpenViking if configured and reachable, otherwise the local SQLite fallback."""
    m = cfg.get("memory", {})
    if m.get("backend", "openviking") == "openviking":
        try:
            from .openviking_store import OpenVikingMemory

            return OpenVikingMemory(
                url=m.get("url", "http://127.0.0.1:1933"),
                api_key=os.environ.get("OPENVIKING_API_KEY") or m.get("api_key") or None,
                commit_every=int(m.get("commit_every", 20)),
            )
        except Exception as e:  # server down, package missing
            log.warning("OpenViking unavailable (%s). Using local memory instead.", e)
    return LocalMemory(data_dir / "memory.sqlite3")


__all__ = ["Memory", "LocalMemory", "build_memory"]
