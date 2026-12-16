"""Fallback memory: a SQLite file with full-text search.

Used when the OpenViking server isn't running, so JARVIS always works. It
keeps explicit facts and the conversation log, and recalls by keyword. It does
not extract facts on its own; that is what OpenViking adds.
"""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path


class LocalMemory:
    name = "local"

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path))
        self.db.executescript(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS notes USING fts5(kind, role, text, ts UNINDEXED);
            """
        )

    def _add(self, kind: str, role: str, text: str) -> None:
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
        rows = self.db.execute(
            # facts first, then best keyword match
            "SELECT kind, text FROM notes WHERE notes MATCH ? ORDER BY (kind='fact') DESC, rank LIMIT ?",
            (match, limit),
        ).fetchall()
        return [("Fact: " if k == "fact" else "Earlier: ") + t[:400] for k, t in rows]

    def facts(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT text FROM notes WHERE kind='fact' ORDER BY ts")]

    def commit(self) -> None:
        pass

    def close(self) -> None:
        self.db.close()
