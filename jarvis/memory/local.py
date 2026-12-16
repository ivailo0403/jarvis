"""Fallback memory: a SQLite file with full-text search.

Used when the OpenViking server isn't running, so JARVIS always works. It
keeps explicit facts and the conversation log, and recalls by keyword. It does
not extract facts on its own; that is what OpenViking adds.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path


class LocalMemory:
    name = "local"

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # The dashboard talks to memory from several threads (page, mic, hotkey), so share one
        # connection and guard it with a lock.
        self._lock = threading.Lock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False)
        self.db.executescript(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS notes USING fts5(kind, role, text, ts UNINDEXED);
            """
        )

    def _add(self, kind: str, role: str, text: str) -> None:
        with self._lock:
            self.db.execute("INSERT INTO notes(kind, role, text, ts) VALUES (?,?,?,?)", (kind, role, text, time.time()))
            self.db.commit()

    def record(self, role: str, text: str) -> None:
        if text.strip():
            self._add("turn", role, text)

    def remember(self, fact: str) -> None:
        self._add("fact", "user", fact)

    def recall(self, query: str, limit: int = 5) -> list[str]:
        words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2]
        if not words:
            return []
        match = " OR ".join(f'"{w}"' for w in words[:12])
        with self._lock:
            rows = self.db.execute(
                # facts first, then best keyword match
                "SELECT kind, text FROM notes WHERE notes MATCH ? ORDER BY (kind='fact') DESC, rank LIMIT ?",
                (match, limit),
            ).fetchall()
        return [("Fact: " if k == "fact" else "Earlier: ") + t[:400] for k, t in rows]

    def recent(self, limit: int = 12) -> list[str]:
        """Saved facts, newest first. The conversation log is left out: that is for search."""
        with self._lock:
            rows = self.db.execute("SELECT text FROM notes WHERE kind='fact' ORDER BY rowid DESC LIMIT ?",
                                   (limit,)).fetchall()
        return ["Fact: " + r[0][:400] for r in rows]

    def since(self, ts: float) -> list[tuple[str, str, str]]:
        """Everything added from `ts` on, oldest first, as (kind, role, text). Used to hand over
        to the real memory store when it comes up after JARVIS has already started talking."""
        with self._lock:
            return self.db.execute("SELECT kind, role, text FROM notes WHERE CAST(ts AS REAL) >= ? ORDER BY rowid",
                                   (ts,)).fetchall()

    def facts(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self.db.execute("SELECT text FROM notes WHERE kind='fact' ORDER BY ts").fetchall()]

    def commit(self) -> None:
        pass

    def close(self) -> None:
        with self._lock:
            self.db.close()
