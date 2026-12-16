"""The memory interface.

JARVIS "evolves" through memory: every conversation is recorded, the memory
store distils it into lasting facts (preferences, habits, people, past tasks),
and the most relevant ones are pulled back into each new turn. The code does
not rewrite itself; what grows is what it knows about you, and you can read
and edit all of it.
"""

from __future__ import annotations

from typing import Protocol


class Memory(Protocol):
    name: str

    def recall(self, query: str, limit: int = 5) -> list[str]:
        """Short snippets relevant to `query`, best first."""
        ...

    def recent(self, limit: int = 12) -> list[str]:
        """What is stored, newest first, for browsing without a question (same text format as
        recall). Optional: callers fall back to recall() when a store doesn't have it."""
        ...

    def record(self, role: str, text: str) -> None:
        """Add one conversation message to the current session."""
        ...

    def remember(self, fact: str) -> None:
        """Store an explicit fact the user asked to keep."""
        ...

    def commit(self) -> None:
        """Close the current chunk of conversation so the store can learn from it."""
        ...

    def close(self) -> None:
        ...
