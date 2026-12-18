"""Search your own documents by meaning.

JARVIS keeps an index of the documents in your folders (documents.folders in config.yaml; by
default Documents and Desktop): Word, PDF, Excel, PowerPoint, OpenDocument, e-books, notes and
plain text. Each file is cut into passages, and each passage gets
  - a keyword entry (SQLite full-text search; always works), and
  - a meaning vector from the embedding server JARVIS already runs for memory (the `embed`
    service), so "supplier prices for paint" also finds a passage that never uses those words.
Both lists are merged (reciprocal rank fusion) and the best passages come back with their files.

Why not OpenViking's own resource import: it writes a summary of every file with the brain, which
would keep the graphics card busy for hours. Embeddings run on the processor, a passage at a time.

The index is data/documents.sqlite3, on this PC only. It refreshes in the background while JARVIS
is idle, and on request (documents_index). Passages are passed through the secret filter before
the brain sees them.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import sqlite3
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable, Iterable

import httpx

from ..redact import redact
from .registry import Registry, Risk, Tool, ToolContext, params

log = logging.getLogger(__name__)

TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".tsv", ".html", ".htm", ".rtf", ".srt", ".vtt", ".org", ".rst", ".tex"}
OFFICE_EXT = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub", ".pdf"}
EXTENSIONS = TEXT_EXT | OFFICE_EXT
SKIP_DIRS = {"node_modules", "__pycache__", "venv", ".venv", "site-packages", "appdata", "$recycle.bin",
             "my music", "my pictures", "my videos"}
# Files that look like they hold passwords or keys are never read.
# "passes", "pw", "logins" too ("lol passes.txt" was found on the home PC); a "boarding pass" is skipped
# with them, which is a fair price.
SECRET_NAME = re.compile(r"(^\.env|\.(key|pem|pfx|p12|kdbx|ppk)$|id_rsa|id_ed25519|credential|password|passwd|logins|парол"
                         r"|secret|token|wallet|recovery|backup.?codes|2fa|api.?keys?|licen[cs]e.?keys?"
                         r"|(?<![a-z])(?:pass(?:es|code|codes|phrase|phrases|key|keys|wd|words?)?|pw|pwd|pwds|pins?"
                         r"|logins?|акаунт\w*|пасове|пин(?:ове)?)(?![a-z]))", re.I)
# Lines that look like saved logins: "password: x", "user = x", "name@mail.com : secret", or a short
# line with a password-like word (letters with digits and capitals or symbols).
LOGIN_LABEL = re.compile(r"\b(?:pass(?:word|wd|code)?|pwd|pw|pin|парола|пароли|login|log-?in|user(?:name)?|e-?mail|"
                         r"имейл|потребител|акаунт)\b\s*[:=\-–]\s*\S", re.I)
EMAIL_PAIR = re.compile(r"^\s*\S+@\S+\.\w+\s*[:|/;,\t ]\s*\S{4,}\s*$")
PASSWORDISH = re.compile(r"^(?=.*[a-zа-я])(?=.*\d)(?=.*(?:[A-ZА-Я]|[!@#$%^&*?_+=~.\-])).{6,64}$")


def looks_private(text: str) -> bool:
    """True when a document looks like a list of logins or passwords: such files are never indexed."""
    lines = [ln.strip() for ln in text.splitlines()[:400] if ln.strip()]
    if not lines:
        return False
    labelled = sum(bool(LOGIN_LABEL.search(ln)) for ln in lines)
    pairs = sum(bool(EMAIL_PAIR.match(ln)) for ln in lines)
    short = [ln for ln in lines if len(ln.split()) <= 4 and not ln.endswith((".", "?", "!"))]
    cred = sum(any(PASSWORDISH.match(w) and "@" not in w and not re.fullmatch(r"[\d.,:/\-]+\w{0,3}", w)
                   for w in ln.split()) for ln in short)
    if pairs >= 2 or (labelled >= 2 and re.search(r"pass|pwd|\bpw\b|парол|\bpin\b", text, re.I)):
        return True
    return len(lines) >= 3 and len(lines) <= 300 and cred >= 3 and cred / len(lines) >= 0.4
# Windows: a cloud-only file (OneDrive "files on demand") would be downloaded just to be read. Skip those.
CLOUD_ONLY = 0x1000 | 0x40000 | 0x400000  # OFFLINE, RECALL_ON_OPEN, RECALL_ON_DATA_ACCESS
MAX_TEXT_FILE = 5 * 1024 * 1024
MAX_BINARY_FILE = 60 * 1024 * 1024
MAX_MEMBER = 40 * 1024 * 1024  # bytes read from one part of a .docx/.xlsx/... (zip bombs)
MAX_CHARS = 300_000  # text kept from one file (about 400 passages)
MAX_PASSAGES = 150_000
CHUNK, OVERLAP = 700, 100  # characters; small enough for an embedding server's 512-token batch
BATCH = 8
QWEN_QUERY = "Instruct: Given a search query, retrieve passages from the user's documents that answer it\nQuery: "


# ---- reading files ------------------------------------------------------------------------------
def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1251", errors="replace")  # older Bulgarian Windows files


def _strip_tags(xml: str, breaks: Iterable[str] = (), tabs: Iterable[str] = ()) -> str:
    for tag in breaks:
        xml = re.sub(rf"</{tag}>|<{tag}\s*/>", "\n", xml)
    for tag in tabs:
        xml = re.sub(rf"<{tag}\s*/>", "\t", xml)
    xml = re.sub(r"<(script|style)\b.*?</\1>", " ", xml, flags=re.S | re.I)
    return html.unescape(re.sub(r"<[^>]+>", "", xml))


def _member(zf: zipfile.ZipFile, name: str) -> str:
    with zf.open(name) as f:
        return f.read(MAX_MEMBER).decode("utf-8", errors="replace")


def _docx(zf: zipfile.ZipFile) -> str:
    names = ["word/document.xml"] + sorted(n for n in zf.namelist() if re.match(r"word/(header|footer|footnotes)\d*\.xml", n))
    return "\n".join(_strip_tags(_member(zf, n), ("w:p",), ("w:tab",)).replace("\u00a0", " ")
                     for n in names if n in zf.namelist())


def _pptx(zf: zipfile.ZipFile) -> str:
    slides = sorted((n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                    key=lambda n: int(re.findall(r"\d+", n)[-1]))
    return "\n\n".join(f"Slide {i}:\n" + _strip_tags(_member(zf, n), ("a:p",)) for i, n in enumerate(slides, 1))


def _xlsx(zf: zipfile.ZipFile) -> str:
    shared = []
    if "xl/sharedStrings.xml" in zf.namelist():
        shared = [_strip_tags(si) for si in re.findall(r"<si>(.*?)</si>", _member(zf, "xl/sharedStrings.xml"), re.S)]
    names = {}
    if "xl/workbook.xml" in zf.namelist():
        for i, m in enumerate(re.finditer(r"<sheet\b[^>]*\bname=\"([^\"]*)\"", _member(zf, "xl/workbook.xml")), 1):
            names[i] = html.unescape(m.group(1))
    out = []
    sheets = sorted((n for n in zf.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
                    key=lambda n: int(re.findall(r"\d+", n)[-1]))
    for n in sheets:
        rows = []
        for row in re.findall(r"<row\b[^>]*>(.*?)</row>", _member(zf, n), re.S):
            cells = []
            for attrs, body in re.findall(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                kind = re.search(r'\bt="(\w+)"', attrs)
                v = re.search(r"<v>(.*?)</v>", body or "", re.S)
                if kind and kind.group(1) == "s" and v:
                    try:
                        cells.append(shared[int(v.group(1))])
                    except (ValueError, IndexError):
                        pass
                elif kind and kind.group(1) == "inlineStr":
                    cells.append(_strip_tags(body or ""))
                elif v:
                    cells.append(html.unescape(v.group(1)))
            if any(c.strip() for c in cells):
                rows.append("\t".join(c.strip() for c in cells))
        if rows:
            num = int(re.findall(r"\d+", n)[-1])
            out.append(f"Sheet {names.get(num, num)}:\n" + "\n".join(rows))
    return "\n\n".join(out)


def _odf(zf: zipfile.ZipFile) -> str:
    return _strip_tags(_member(zf, "content.xml"), ("text:p", "text:h", "table:table-row"), ("text:tab", "table:table-cell"))


def _epub(zf: zipfile.ZipFile) -> str:
    names = zf.namelist()
    order: list[str] = []
    try:  # the book's own reading order (its spine)
        opf = re.search(r'full-path="([^"]+)"', _member(zf, "META-INF/container.xml")).group(1)
        base = opf.rsplit("/", 1)[0] + "/" if "/" in opf else ""
        text = _member(zf, opf)
        items = dict(re.findall(r'<item\b[^>]*\bid="([^"]+)"[^>]*\bhref="([^"]+)"', text))
        items.update({k: v for v, k in re.findall(r'<item\b[^>]*\bhref="([^"]+)"[^>]*\bid="([^"]+)"', text)})
        order = [base + items[i] for i in re.findall(r'<itemref\b[^>]*\bidref="([^"]+)"', text) if i in items]
    except Exception:
        pass
    order = [n for n in order if n in names] or sorted(n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")))
    parts, total = [], 0
    for n in order:
        parts.append(_strip_tags(_member(zf, n), ("p", "div", "h1", "h2", "h3", "li", "br")))
        total += len(parts[-1])
        if total > MAX_CHARS:
            break
    return "\n".join(parts)


def _pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    reader = PdfReader(str(path))
    if reader.is_encrypted:
        return ""
    parts, total = [], 0
    for i, page in enumerate(reader.pages[:300], 1):
        text = (page.extract_text() or "").strip()
        if text:
            parts.append(f"Page {i}:\n{text}")
            total += len(text)
        if total > MAX_CHARS:
            break
    return "\n\n".join(parts)


def _rtf(text: str) -> str:
    text = re.sub(r"\{\\\*[^{}]*\}", "", text)
    text = re.sub(r"\\'([0-9a-f]{2})", lambda m: bytes([int(m.group(1), 16)]).decode("cp1251", errors="replace"), text)
    text = re.sub(r"\\u(-?\d+)\??", lambda m: chr(int(m.group(1)) % 65536), text)
    text = re.sub(r"\\(par|line)\b ?", "\n", text)
    text = re.sub(r"\\[a-z]+-?\d* ?", "", text)
    return text.replace("{", "").replace("}", "")


def extract(path: Path) -> str:
    """The readable text of a document ('' when it has none or can't be read)."""
    ext = path.suffix.lower()
    size = path.stat().st_size
    if ext in TEXT_EXT:
        if size > MAX_TEXT_FILE:
            return ""
        text = _decode(path.read_bytes())
        if ext in (".html", ".htm"):
            text = _strip_tags(text, ("p", "div", "br", "li", "tr", "h1", "h2", "h3"))
        elif ext == ".rtf":
            text = _rtf(text)
        return text[:MAX_CHARS]
    if ext not in OFFICE_EXT or size > MAX_BINARY_FILE:
        return ""
    if ext == ".pdf":
        return _pdf(path)[:MAX_CHARS]
    with zipfile.ZipFile(path) as zf:
        reader = {".docx": _docx, ".pptx": _pptx, ".xlsx": _xlsx, ".epub": _epub}.get(ext, _odf)
        return reader(zf)[:MAX_CHARS]


def passages(text: str, size: int = CHUNK, overlap: int = OVERLAP) -> list[str]:
    """Cut text into overlapping passages, at a paragraph, line or sentence end where possible."""
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n\s*", "\n\n", text).strip()
    out, start, n = [], 0, len(text)
    while start < n:
        end = min(n, start + size)
        if end < n:
            floor = start + size // 2
            for mark in ("\n\n", "\n", ". ", "? ", "! ", "; ", ", ", " "):
                cut = text.rfind(mark, floor, end)
                if cut > start:
                    end = cut + len(mark)
                    break
        piece = text[start:end].strip()
        if len(piece) > 1:
            out.append(piece)
        if end >= n:
            break
        nxt = max(end - overlap, start + 1)
        space = text.find(" ", nxt, end)
        start = space + 1 if space != -1 else nxt
    return out


# ---- the meaning model --------------------------------------------------------------------------
class Embedder:
    """The embedding server's OpenAI-style /v1/embeddings endpoint (llama.cpp llama-server --embedding)."""

    def __init__(self, url: str, headers: dict | None = None, query_prefix: str = "", timeout: float = 120.0) -> None:
        self.url = url.rstrip("/")
        self.headers = headers or {}
        self.query_prefix = query_prefix
        self.timeout = timeout

    def _post(self, texts: list[str], timeout: float | None = None) -> list[list[float]]:
        r = httpx.post(self.url + "/embeddings", json={"input": texts, "model": "embed"},
                       headers=self.headers, timeout=timeout or self.timeout)
        r.raise_for_status()
        data = sorted(r.json()["data"], key=lambda d: d.get("index", 0))
        return [d["embedding"] for d in data]

    def embed(self, texts: list[str]) -> list[list[float] | None]:
        """One vector per text. A text the server refuses (too long) is retried shorter, then skipped (None)."""
        try:
            return list(self._post(texts))
        except httpx.HTTPStatusError:
            pass  # one of them is too long: try them one at a time
        out: list[list[float] | None] = []
        for t in texts:
            vec = None
            while vec is None:
                try:
                    vec = self._post([t])[0]
                except httpx.HTTPStatusError:
                    if len(t) < 200:
                        break
                    t = t[: len(t) // 2]
            out.append(vec)
        return out

    def query(self, text: str) -> list[float] | None:
        try:
            return self._post([self.query_prefix + text], timeout=15)[0]
        except Exception:
            return None

    def up(self) -> bool:
        try:
            return httpx.get(self.url.rsplit("/v1", 1)[0] + "/health", headers=self.headers, timeout=3).status_code == 200
        except Exception:
            return False


def embedder_for(cfg: dict, data_dir: Path) -> Embedder | None:
    """Where the meaning model is: documents.embed_url, or the `embed` service JARVIS starts."""
    from ..config import PROJECT_DIR
    from ..services import _fill

    from ..config import resolve_dir

    dcfg = cfg.get("documents") or {}
    # The service's key lives in the configured data folder, even when this runs with a sandbox data
    # folder (scripts/test_drive.py): the embed server was started with that key.
    configured = (cfg.get("paths") or {}).get("data")
    places = {"root": PROJECT_DIR, "data": resolve_dir(str(configured)) if configured else data_dir, "home": Path.home()}
    svc = next((s for s in cfg.get("services") or [] if s.get("name") == dcfg.get("service", "embed")), None)
    url, headers, prefix = dcfg.get("embed_url") or "", {}, dcfg.get("query_prefix")
    argv = [str(a) for a in (svc or {}).get("command") or []]
    if not url and svc and svc.get("health"):
        url = svc["health"].rsplit("/health", 1)[0] + "/v1"
    if not url:
        return None
    key_file = dcfg.get("api_key_file") or (argv[argv.index("--api-key-file") + 1] if "--api-key-file" in argv[:-1] else "")
    if key_file:
        try:
            headers["Authorization"] = "Bearer " + Path(_fill(key_file, places)).read_text(encoding="utf-8").strip()
        except OSError:
            pass
    if prefix is None:  # Qwen3-Embedding wants an instruction in front of a query (not in front of passages)
        prefix = QWEN_QUERY if re.search(r"qwen3.?embed", " ".join(argv), re.I) else ""
    return Embedder(url, headers, prefix)


# ---- the index ----------------------------------------------------------------------------------
def _key(p: str | Path) -> str:
    return str(p).replace("\\", "/").rstrip("/").lower()


class Index:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA secure_delete=ON")  # a dropped private file leaves no readable text behind
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, mtime REAL, size INTEGER, parts INTEGER, at REAL, note TEXT);
            CREATE TABLE IF NOT EXISTS chunks(id INTEGER PRIMARY KEY, path TEXT, n INTEGER, text TEXT, vec BLOB);
            CREATE INDEX IF NOT EXISTS chunks_path ON chunks(path);
            CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        """)
        try:
            self.db.executescript("""
                CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(text, content='chunks', content_rowid='id',
                                                                  tokenize='unicode61 remove_diacritics 2');
                CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
                    INSERT INTO fts(rowid, text) VALUES (new.id, new.text); END;
                CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
                    INSERT INTO fts(fts, rowid, text) VALUES ('delete', old.id, old.text); END;
            """)
            self.fts = True
        except sqlite3.OperationalError:  # an SQLite built without full-text search: plain word matching instead
            self.fts = False
        self.db.commit()

    # bookkeeping
    def meta(self, k: str, default: str = "") -> str:
        with self.lock:
            row = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return row[0] if row else default

    def set_meta(self, k: str, v: str) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (k, v))
            self.db.commit()

    def known(self) -> dict[str, tuple[float, int]]:
        with self.lock:
            return {p: (m, s) for p, m, s in self.db.execute("SELECT path, mtime, size FROM files")}

    def counts(self) -> dict:
        with self.lock:
            files = self.db.execute("SELECT COUNT(*), COALESCE(SUM(parts > 0), 0) FROM files").fetchone()
            chunks = self.db.execute("SELECT COUNT(*), COUNT(vec) FROM chunks").fetchone()
        return {"files": files[0], "with_text": files[1], "passages": chunks[0], "vectors": chunks[1]}

    def put(self, path: str, mtime: float, size: int, parts: list[str], note: str = "") -> None:
        with self.lock:
            self.db.execute("DELETE FROM chunks WHERE path=?", (path,))
            self.db.executemany("INSERT INTO chunks(path, n, text) VALUES (?, ?, ?)",
                                [(path, i, t) for i, t in enumerate(parts)])
            self.db.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?, ?, ?)",
                            (path, mtime, size, len(parts), time.time(), note))
            self.db.commit()

    def drop(self, paths: Iterable[str]) -> int:
        paths = list(paths)
        with self.lock:
            for p in paths:
                self.db.execute("DELETE FROM chunks WHERE path=?", (p,))
                self.db.execute("DELETE FROM files WHERE path=?", (p,))
            self.db.commit()
        return len(paths)

    def wipe_free_space(self) -> None:
        """After private files are dropped: write the change through and clear the old pages."""
        with self.lock:
            if self.fts:
                self.db.execute("INSERT INTO fts(fts) VALUES ('optimize')")
                self.db.commit()
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.db.execute("VACUUM")

    def text_of(self, path: str) -> str:
        with self.lock:
            rows = self.db.execute("SELECT text FROM chunks WHERE path=? ORDER BY n", (path,)).fetchall()
        return "\n".join(r[0] for r in rows)

    def pending(self, limit: int) -> list[tuple[int, str, str]]:
        with self.lock:
            return self.db.execute("SELECT id, path, text FROM chunks WHERE vec IS NULL ORDER BY id LIMIT ?", (limit,)).fetchall()

    def set_vectors(self, rows: list[tuple[int, bytes]]) -> None:
        with self.lock:
            self.db.executemany("UPDATE chunks SET vec=? WHERE id=?", [(v, i) for i, v in rows])
            self.db.commit()

    def forget_vectors(self) -> None:
        with self.lock:
            self.db.execute("UPDATE chunks SET vec=NULL")
            self.db.commit()

    # searching
    def keyword(self, query: str, limit: int = 50, under: str = "") -> list[int]:
        words = [w for w in re.findall(r"[^\W_]+", query.lower()) if len(w) > 1][:12]
        if not words:
            return []
        like = (under + "/%") if under else "%"
        with self.lock:
            if self.fts:
                q = " OR ".join(f'"{w}"*' for w in words)
                try:
                    return [r[0] for r in self.db.execute(
                        "SELECT c.id FROM fts JOIN chunks c ON c.id = fts.rowid WHERE fts MATCH ? AND c.path LIKE ? "
                        "ORDER BY bm25(fts) LIMIT ?", (q, like, limit))]
                except sqlite3.OperationalError:
                    pass
            hits = []
            for cid, text in self.db.execute("SELECT id, text FROM chunks WHERE path LIKE ?", (like,)):
                low = text.lower()
                score = sum(w in low for w in words)
                if score:
                    hits.append((score, cid))
        return [cid for _, cid in sorted(hits, reverse=True)[:limit]]

    def nearest(self, vec: list[float], limit: int = 50, under: str = "") -> list[tuple[int, float]]:
        import numpy as np

        q = np.asarray(vec, dtype=np.float32)
        q /= np.linalg.norm(q) or 1.0
        like = (under + "/%") if under else "%"
        best: list[tuple[float, int]] = []
        with self.lock:
            cur = self.db.execute("SELECT id, vec FROM chunks WHERE length(vec) > 0 AND path LIKE ?", (like,))
            while True:
                rows = cur.fetchmany(4096)
                if not rows:
                    break
                ids = [r[0] for r in rows]
                mat = np.stack([np.frombuffer(r[1], dtype=np.float16) for r in rows]).astype(np.float32)
                if mat.shape[1] != q.shape[0]:
                    continue  # vectors from another model, about to be redone
                scores = mat @ q
                top = np.argsort(-scores)[:limit]
                best += [(float(scores[i]), ids[i]) for i in top]
                best = sorted(best, reverse=True)[:limit]
        return [(cid, s) for s, cid in best]

    def chunk(self, cid: int) -> tuple[str, int, str] | None:
        with self.lock:
            return self.db.execute("SELECT path, n, text FROM chunks WHERE id=?", (cid,)).fetchone()

    def close(self) -> None:
        with self.lock:
            self.db.close()


def _pack(vec: list[float]) -> bytes:
    import numpy as np

    v = np.asarray(vec, dtype=np.float32)
    v /= np.linalg.norm(v) or 1.0
    return v.astype(np.float16).tobytes()


# ---- keeping it fresh ---------------------------------------------------------------------------
def folders_for(cfg: dict, data_dir: Path) -> list[Path]:
    dcfg = cfg.get("documents") or {}
    names = list(dcfg.get("folders") or []) + _extra(data_dir)
    out, seen = [], set()
    for n in names:
        p = Path(os.path.expandvars(str(n))).expanduser()
        if p.is_dir() and _key(p) not in seen:
            seen.add(_key(p))
            out.append(p)
    return out


def _extra_path(data_dir: Path) -> Path:
    return Path(data_dir) / "documents.json"


def _extra(data_dir: Path) -> list[str]:
    try:
        return list(json.loads(_extra_path(data_dir).read_text(encoding="utf-8")).get("folders") or [])
    except (OSError, ValueError):
        return []


def _set_extra(data_dir: Path, folders: list[str]) -> None:
    _extra_path(data_dir).write_text(json.dumps({"folders": folders}, ensure_ascii=False, indent=1), encoding="utf-8")


def walk(folders: list[Path], skip: list[Path]) -> Iterable[Path]:
    skip_keys = [_key(s) for s in skip]
    for root in folders:
        for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
            here = _key(dirpath)
            keep = []
            for d in dirnames:
                full = os.path.join(dirpath, d)
                k = _key(full)
                if d.startswith((".", "$", "~")) or d.lower() in SKIP_DIRS or os.path.islink(full) \
                        or (hasattr(os.path, "isjunction") and os.path.isjunction(full)) \
                        or any(k == s or k.startswith(s + "/") for s in skip_keys):
                    continue
                keep.append(d)
            dirnames[:] = keep
            if any(here == s or here.startswith(s + "/") for s in skip_keys):
                continue
            for name in filenames:
                if name.startswith(("~$", ".")) or SECRET_NAME.search(name):
                    continue
                if os.path.splitext(name)[1].lower() in EXTENSIONS:
                    yield Path(dirpath) / name


class Indexer:
    """Builds and refreshes the index on its own thread, and only while JARVIS is idle."""

    def __init__(self, cfg: dict, data_dir: Path, busy: Callable[[], bool] | None = None) -> None:
        self.cfg, self.data_dir = cfg, Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.index = Index(self.data_dir / "documents.sqlite3")
        self.embedder = embedder_for(cfg, self.data_dir)
        self.busy = busy or (lambda: False)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.running = False  # reading or embedding right now
        self.last = 0.0  # when the last full pass finished
        self.note = ""

    # the thread
    def start(self, delay: float | None = None) -> "Indexer":
        if self._thread is None or not self._thread.is_alive():
            d = float((self.cfg.get("documents") or {}).get("start_delay", 120)) if delay is None else delay
            self._thread = threading.Thread(target=self._loop, args=(d,), name="jarvis-documents", daemon=True)
            self._thread.start()
        return self

    def poke(self) -> None:
        """Run a pass now instead of waiting for the next one."""
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _loop(self, delay: float) -> None:
        self._wake.wait(delay)
        every = float((self.cfg.get("documents") or {}).get("refresh_minutes", 60)) * 60
        while not self._stop.is_set():
            self._wake.clear()
            try:
                self.refresh()
            except Exception as e:  # a bad file or a full disk must not end the thread
                self.note = f"last pass stopped: {e}"
            self._wake.wait(every)

    def _wait_idle(self) -> bool:
        """Sleep while JARVIS works. False when it's time to stop."""
        while self.busy() and not self._stop.is_set():
            time.sleep(1.0)
        return not self._stop.is_set()

    # the work
    def refresh(self, budget: float | None = None) -> dict:
        """Read new and changed files, forget removed ones, then embed what is waiting.
        budget: seconds to spend at most (None = until done)."""
        from ..config import PROJECT_DIR

        until = time.time() + budget if budget else None
        folders = folders_for(self.cfg, self.data_dir)
        self.forget_private()
        known = self.index.known()
        seen: set[str] = set()
        done = {"read": 0, "removed": 0, "embedded": 0, "complete": False}
        self.running = True
        try:
            total = self.index.counts()["passages"]
            for f in walk(folders, [PROJECT_DIR, self.data_dir]):
                if until and time.time() > until or not self._wait_idle():
                    return done
                k = _key(f)
                seen.add(k)
                try:
                    st = f.stat()
                except OSError:
                    continue
                if getattr(st, "st_file_attributes", 0) & CLOUD_ONLY:
                    seen.discard(k)
                    continue
                if known.get(k) == (st.st_mtime, st.st_size):
                    continue
                note = ""
                try:
                    text = extract(f)
                    parts = passages(text)
                    if looks_private(text):
                        parts, note = [], "private (looks like logins), not read"
                except Exception as e:  # damaged, password-protected, or not what its name says
                    parts, note = [], f"{type(e).__name__}"
                parts = parts[: max(0, MAX_PASSAGES - total)]
                total += len(parts)
                self.index.put(k, st.st_mtime, st.st_size, parts, note)
                done["read"] += 1
            done["removed"] = self.index.drop(p for p in known if p not in seen)
            done["embedded"] = self.embed_waiting(until)
            done["complete"] = True
            self.last = time.time()
            return done
        finally:
            self.running = False

    PRIVACY_RULES = "2"  # raise when SECRET_NAME or looks_private change, so old entries are checked again

    def forget_private(self) -> int:
        """Drop files the privacy rules now skip, by name, and (once per rules change) by their text."""
        known = self.index.known()
        gone = [k for k in known if SECRET_NAME.search(k.rsplit("/", 1)[-1])]
        if self.index.meta("privacy") != self.PRIVACY_RULES:
            gone += [k for k in known if k not in gone and looks_private(self.index.text_of(k))]
        if gone:
            self.index.drop(gone)
            self.index.wipe_free_space()
            log.info("documents: dropped %d private file(s) from the index", len(gone))
        self.index.set_meta("privacy", self.PRIVACY_RULES)
        return len(gone)

    def embed_waiting(self, until: float | None = None) -> int:
        e = self.embedder
        if e is None or not e.up():
            return 0
        made = 0
        while not self._stop.is_set():
            if until and time.time() > until or not self._wait_idle():
                break
            rows = self.index.pending(BATCH)
            if not rows:
                break
            texts = [f"{Path(p).name}\n{t}" for _, p, t in rows]  # the file name helps the meaning
            try:
                vecs = e.embed(texts)
            except Exception as err:  # server stopped (Sleep pressed): pick up next time
                self.note = f"meaning search paused: {type(err).__name__}"
                break
            if not self._check_model(vecs):
                continue
            # a passage the server can't take at all gets an empty vector, so it isn't retried forever
            self.index.set_vectors([(cid, _pack(v) if v else b"") for (cid, _, _), v in zip(rows, vecs)])
            made += len(rows)
            time.sleep(0.05)
        return made

    def _check_model(self, vecs: list) -> bool:
        """A different embedding model (other size) makes the old vectors useless: redo them."""
        dims = next((len(v) for v in vecs if v), 0)
        if not dims:
            return True
        old = self.index.meta("dims")
        if old and old != str(dims):
            self.index.forget_vectors()
            self.index.set_meta("dims", str(dims))
            return False
        if not old:
            self.index.set_meta("dims", str(dims))
        return True

    def search(self, query: str, limit: int = 6, under: str = "") -> tuple[list[dict], bool]:
        """Best passages, at most two per file. Returns (hits, meaning search was used)."""
        under = _key(Path(os.path.expandvars(under)).expanduser()) if under else ""
        ranks: dict[int, float] = {}
        for r, cid in enumerate(self.index.keyword(query, 50, under)):
            ranks[cid] = ranks.get(cid, 0) + 1 / (60 + r)
        used = False
        vec = self.embedder.query(query) if self.embedder else None
        if vec:
            used = True
            for r, (cid, score) in enumerate(self.index.nearest(vec, 50, under)):
                ranks[cid] = ranks.get(cid, 0) + 1 / (60 + r) + (0.01 if score > 0.6 else 0)
        hits, per_file = [], {}
        for cid in sorted(ranks, key=ranks.get, reverse=True):
            row = self.index.chunk(cid)
            if not row:
                continue
            path, n, text = row
            if per_file.get(path, 0) >= 2 or SECRET_NAME.search(path.rsplit("/", 1)[-1]):
                continue
            per_file[path] = per_file.get(path, 0) + 1
            hits.append({"path": path, "part": n + 1, "text": text, "score": ranks[cid]})
            if len(hits) >= limit:
                break
        return hits, used

    def close(self) -> None:
        self.stop()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.index.close()


_INDEXERS: dict[str, Indexer] = {}
_ILOCK = threading.Lock()


def indexer(ctx_or_cfg, data_dir: Path | None = None, busy: Callable[[], bool] | None = None,
            start: bool = True, delay: float | None = None) -> Indexer:
    """The one indexer for this data folder (made and started on first use)."""
    cfg = getattr(ctx_or_cfg, "cfg", ctx_or_cfg)
    data_dir = Path(data_dir or ctx_or_cfg.data_dir)
    with _ILOCK:
        ix = _INDEXERS.get(_key(data_dir))
        if ix is None:
            ix = _INDEXERS[_key(data_dir)] = Indexer(cfg, data_dir, busy)
        elif busy is not None:
            ix.busy = busy
    if start:
        ix.start(delay)
    return ix


def close_all() -> None:
    with _ILOCK:
        for ix in _INDEXERS.values():
            ix.close()
        _INDEXERS.clear()


# ---- tools --------------------------------------------------------------------------------------
def _shown(path: str, real: dict[str, str]) -> str:
    return real.get(path, path)


def _real_names(paths: Iterable[str], folders: list[Path]) -> dict[str, str]:
    """The index keeps lower-case paths; show the file's own spelling when it still exists."""
    out = {}
    for p in paths:
        for root in folders:
            if p.startswith(_key(root) + "/"):
                rel = p[len(_key(root)) + 1:]
                try:
                    cur = root
                    for part in rel.split("/"):
                        cur = next(c for c in cur.iterdir() if c.name.lower() == part)
                    out[p] = str(cur)
                except (StopIteration, OSError):
                    pass
                break
    return out


def search_documents(ctx: ToolContext, query: str, folder: str = "", limit: int = 6) -> str:
    ix = indexer(ctx)
    c = ix.index.counts()
    if c["passages"] == 0:
        ix.poke()
        if c["files"] == 0:
            return ("Your documents aren't read yet: I've started reading them now (it runs while you're not using me). "
                    "Ask again in a few minutes. Meanwhile search_files finds files by name.")
    hits, used = ix.search(query, max(1, min(int(limit or 6), 12)), folder)
    if not hits:
        return f"Nothing in your documents matches '{query}'." + ("" if used else " (Only exact words were searched: the meaning model is off.)")
    real = _real_names({h["path"] for h in hits}, folders_for(ctx.cfg, ctx.data_dir))
    head = f"{len(hits)} passages from {len({h['path'] for h in hits})} files"
    head += " (by meaning and words)" if used else " (by words only: the meaning model is off)"
    if c["vectors"] < c["passages"]:
        head += f"; still reading: {c['vectors']:,} of {c['passages']:,} passages have meaning so far"
    rows = [head + ". read_file opens a whole file."]
    for i, h in enumerate(hits, 1):
        snippet = redact(re.sub(r"\s+", " ", h["text"]).strip())[:500]
        rows.append(f"{i}. {_shown(h['path'], real)} (part {h['part']})\n   {snippet}")
    return "\n".join(rows)


def documents_index(ctx: ToolContext, action: str = "status", folder: str = "") -> str:
    ix = indexer(ctx)
    if action == "refresh":
        ix.poke()
        return "Reading your documents again now; new and changed files will be searchable within a few minutes."
    if action in ("add", "remove"):
        if not folder:
            return "ERROR: give the folder."
        p = Path(os.path.expandvars(folder)).expanduser().resolve()
        extra = _extra(ctx.data_dir)
        if action == "add":
            if not p.is_dir():
                return f"No such folder: {p}"
            if _key(p) not in {_key(x) for x in extra}:
                _set_extra(ctx.data_dir, extra + [str(p)])
            ix.poke()
            return f"Added {p}. Reading it now."
        kept = [x for x in extra if _key(x) != _key(p)]
        if len(kept) == len(extra):
            listed = [str(x) for x in (ctx.cfg.get("documents") or {}).get("folders") or []]
            return f"{p} isn't one of the folders you added." + (f" Folders from config.yaml ({', '.join(listed)}) are changed there." if listed else "")
        _set_extra(ctx.data_dir, kept)
        ix.poke()
        return f"Removed {p}; its files leave the index on the next pass (now)."
    c = ix.index.counts()
    folders = folders_for(ctx.cfg, ctx.data_dir)
    meaning = "on" if ix.embedder and ix.embedder.up() else "off (no embedding server answering)"
    when = time.strftime("%H:%M", time.localtime(ix.last)) if ix.last else "not yet"
    lines = [f"Folders: {', '.join(str(f) for f in folders) or 'none'}",
             f"Files: {c['files']:,} ({c['with_text']:,} with text); passages: {c['passages']:,}, "
             f"{c['vectors']:,} with meaning", f"Meaning search: {meaning}",
             f"Last full pass: {when}" + (" (reading now)" if ix.running else "")]
    if ix.note:
        lines.append(f"Note: {ix.note}")
    return "\n".join(lines)


def _folder_risk(a: dict, c: ToolContext) -> Risk:
    if a.get("action") == "add" and a.get("folder"):
        return Risk.SAFE if c.inside_roots(c.resolve(str(a["folder"]))) else Risk.CONFIRM
    return Risk.SAFE


def register(reg: Registry) -> None:
    reg.add(Tool("search_documents",
                 "Search the user's own documents (Word, PDF, Excel, PowerPoint, notes, e-books, text) by meaning and "
                 "words; finds the passage even when it's worded differently. Returns passages with their files. "
                 "folder: only look inside this folder.",
                 params(["query"], query={"type": "string"}, folder={"type": "string"}, limit={"type": "integer"}),
                 search_documents, describe=lambda a: f"Search documents for '{a.get('query', '')}'"))
    reg.add(Tool("documents_index",
                 "The document index behind search_documents. action status (what's indexed), refresh (read changes "
                 "now), add or remove a folder to search.",
                 params([], action={"type": "string", "enum": ["status", "refresh", "add", "remove"]},
                        folder={"type": "string"}),
                 documents_index, risk_fn=_folder_risk,
                 describe=lambda a: f"Document index: {a.get('action', 'status')} {a.get('folder', '')}".strip()))
