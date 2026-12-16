"""Primary memory: OpenViking (https://github.com/volcengine/OpenViking).

OpenViking runs as a local server (default http://127.0.0.1:1933). JARVIS
streams each conversation into an OpenViking session. When a session is
committed, OpenViking extracts lasting memories (preferences, experience,
facts) as readable Markdown under viking://user/<you>/memories/. Each new turn,
JARVIS searches those memories and gives the best matches to the brain.
"""

from __future__ import annotations

import time
from typing import Any


KIND_ORDER = {"memories": 0, "skills": 1, "resources": 2}


def _is_summary(uri: str) -> bool:
    """OpenViking's own folder summaries (.abstract.md / .overview.md) and bare folders aren't memories."""
    name = uri.rstrip("/").rsplit("/", 1)[-1]
    return uri.endswith("/") or name.startswith(".")


def _snippets(result: Any, limit: int) -> list[str]:
    """Pull readable text out of a find() result without assuming its exact shape."""
    items: list[tuple[int, dict]] = []
    if isinstance(result, dict):
        for key in ("memories", "skills", "resources", "results", "items"):
            val = result.get(key)
            if isinstance(val, list):
                items.extend((KIND_ORDER.get(key, 3), v) for v in val if isinstance(v, dict))
    elif isinstance(result, list):
        items = [(3, v) for v in result if isinstance(v, dict)]
    items = [(k, d) for k, d in items if not _is_summary(str(d.get("uri", "")))]
    items.sort(key=lambda kd: (kd[0], -float(kd[1].get("score") or 0)))
    items = [d for _, d in items]
    out: list[str] = []
    for it in items:
        text = it.get("abstract") or it.get("overview") or it.get("content") or it.get("text") or ""
        if text:
            uri = it.get("uri", "")
            out.append(f"{text.strip()[:400]}" + (f"  ({uri})" if uri else ""))
        if len(out) >= limit:
            break
    return out


class OpenVikingMemory:
    name = "openviking"

    def __init__(self, url: str = "http://127.0.0.1:1933", api_key: str | None = None,
                 commit_every: int = 20, session_prefix: str = "jarvis"):
        from openviking_sdk import SyncHTTPClient  # imported here so the fallback works without it

        kwargs: dict[str, Any] = {"url": url}
        if api_key:
            kwargs["api_key"] = api_key
        self.client = SyncHTTPClient(**kwargs)
        self.client.initialize()
        if not self.client.health():
            raise ConnectionError(f"OpenViking at {url} is not healthy")
        self.commit_every = commit_every
        self.session_id = f"{session_prefix}-{time.strftime('%Y%m%d-%H%M%S')}"
        self.client.create_session(session_id=self.session_id)
        self._pending = 0

    def _session(self):
        return self.client.session(session_id=self.session_id)

    def record(self, role: str, text: str) -> None:
        if not text.strip():
            return
        self._session().add_message(role="user" if role == "user" else "assistant", content=text)
        self._pending += 1
        if self._pending >= self.commit_every:
            self.commit()

    def remember(self, fact: str) -> None:
        # Recorded as an explicit user statement, then committed so it is extracted now.
        self._session().add_message(role="user", content=f"Please remember this about me permanently: {fact}")
        self.commit()

    def recall(self, query: str, limit: int = 5) -> list[str]:
        try:
            return _snippets(self.client.find(query=query, limit=limit), limit)
        except Exception:
            return []

    def recent(self, limit: int = 12) -> list[str]:
        """The saved memories themselves, newest first."""
        try:
            files = []
            for user in self.client.ls("viking://user"):
                if not user.get("isDir"):
                    continue
                try:
                    files += self.client.ls(user["uri"].rstrip("/") + "/memories", recursive=True)
                except Exception:  # this user has no memories folder yet
                    continue
            files = [f for f in files if not f.get("isDir") and not _is_summary(f["uri"])
                     and not f["uri"].endswith("/memories/soul.md")]  # OpenViking's own persona file
            files.sort(key=lambda f: str(f.get("modTime") or ""), reverse=True)
            out = []
            for f in files[:limit]:
                try:
                    text = str(self.client.read(f["uri"])).strip()
                except Exception:  # removed or merged while we were listing
                    continue
                if text:
                    out.append(f"{text[:400]}  ({f['uri']})")
            return out
        except Exception:
            return []

    def commit(self) -> None:
        if self._pending == 0:
            return
        try:
            self._session().commit()
        finally:
            self._pending = 0

    def close(self) -> None:
        try:
            self.commit()
        finally:
            self.client.close()
