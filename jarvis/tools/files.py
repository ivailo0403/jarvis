"""File tools. Relative paths resolve inside your JARVIS workspace folder.

Anything outside your allowed folders (config: files.allowed_roots) always
asks first, even reading. Deleting sends to the Recycle Bin, not oblivion.
"""

from __future__ import annotations

import fnmatch
import os
import shutil
import time

from .registry import Registry, Risk, Tool, ToolContext, params

MAX_READ = 20_000


def _outside(args: dict, ctx: ToolContext, *keys: str) -> bool:
    return any(k in args and not ctx.inside_roots(ctx.resolve(str(args[k]))) for k in keys)


def list_dir(ctx: ToolContext, path: str = ".") -> str:
    p = ctx.resolve(path)
    if not p.is_dir():
        return f"Not a folder: {p}"
    rows = []
    for e in sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))[:300]:
        if e.is_dir():
            rows.append(f"[dir]  {e.name}")
        else:
            rows.append(f"{_human(e.stat().st_size):>9}  {e.name}")
    return f"{p}\n" + ("\n".join(rows) or "(empty)")


def _human(n: int) -> str:
    """'14.6 KB' rather than '14,628': small models read the comma as a decimal point."""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def read_file(ctx: ToolContext, path: str, max_chars: int = MAX_READ) -> str:
    p = ctx.resolve(path)
    if not p.is_file():
        return f"No such file: {p}"
    from .documents import OFFICE_EXT, extract

    if p.suffix.lower() in OFFICE_EXT | {".rtf"}:  # Word, PDF, Excel, PowerPoint, e-books: their text
        try:
            text = extract(p) or f"No readable text in {p.name} (a scan, or protected)."
        except Exception as e:
            return f"Can't read {p.name}: {type(e).__name__}"
    else:
        text = p.read_text(encoding="utf-8", errors="replace")
    if len(text) > max_chars:
        return text[:max_chars] + f"\n...[truncated, {len(text):,} chars total]"
    return text


def search_files(ctx: ToolContext, pattern: str, path: str = ".", limit: int = 50) -> str:
    root = ctx.resolve(path)
    hits = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in {"node_modules", "__pycache__"}]
        for name in filenames:
            if fnmatch.fnmatch(name.lower(), pattern.lower()):
                hits.append(os.path.join(dirpath, name))
                if len(hits) >= limit:
                    return "\n".join(hits) + "\n...(more)"
    return "\n".join(hits) or "No matches."


def write_file(ctx: ToolContext, path: str, content: str, mode: str = "create") -> str:
    p = ctx.resolve(path)
    if mode == "create" and p.exists():
        return f"{p} already exists. Use mode='overwrite' or mode='append'."
    p.parent.mkdir(parents=True, exist_ok=True)
    if mode == "overwrite" and p.is_file():
        backups = ctx.data_dir / "backups"  # overwriting doesn't ask, so keep the old version
        backups.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, backups / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**6:06d}-{p.name}")
    with p.open("a" if mode == "append" else "w", encoding="utf-8") as f:
        f.write(content)
    return f"Wrote {len(content):,} chars to {p} ({mode})."


def make_dir(ctx: ToolContext, path: str) -> str:
    p = ctx.resolve(path)
    p.mkdir(parents=True, exist_ok=True)
    return f"Folder ready: {p}"


def move_path(ctx: ToolContext, src: str, dst: str) -> str:
    s, d = ctx.resolve(src), ctx.resolve(dst)
    if not s.exists():
        return f"No such file or folder: {s}"
    if d.exists() and not d.is_dir():
        return f"{d} already exists; not overwriting."
    shutil.move(str(s), str(d))
    return f"Moved {s} -> {d}"


def delete_path(ctx: ToolContext, path: str) -> str:
    p = ctx.resolve(path)
    if not p.exists():
        return f"No such file or folder: {p}"
    from send2trash import send2trash

    send2trash(str(p))
    return f"Sent to the Recycle Bin: {p}"


def _read_risk(*keys):
    return lambda a, c: Risk.CONFIRM if _outside(a, c, *keys) else Risk.SAFE


def _write_risk(a: dict, c: ToolContext) -> Risk:
    p = c.resolve(str(a.get("path", "")))
    if not c.inside_roots(p) or p.exists():
        return Risk.CONFIRM  # outside your folders, or would change an existing file
    return Risk.SAFE


def _delete_risk(a: dict, c: ToolContext) -> Risk:
    # One file goes to the Recycle Bin without asking. A whole folder may not fit there, so ask.
    p = c.resolve(str(a.get("path", "")))
    return Risk.SAFE if p.is_file() and c.inside_roots(p) else Risk.CONFIRM


def register(reg: Registry) -> None:
    path = {"type": "string", "description": "File or folder path. Relative paths are inside the JARVIS workspace."}
    reg.add(Tool("list_dir", "List the files and folders in a folder.", params([], path=path), list_dir,
                 risk_fn=_read_risk("path"), describe=lambda a: f"List folder {a.get('path', '.')}"))
    reg.add(Tool("read_file", "Read a file's text (also Word, PDF, Excel, PowerPoint, e-books).", params(["path"], path=path), read_file,
                 risk_fn=_read_risk("path"), describe=lambda a: f"Read file {a['path']}"))
    reg.add(Tool("search_files", "Find files by name pattern (like *.pdf) under a folder.",
                 params(["pattern"], pattern={"type": "string"}, path=path), search_files,
                 risk_fn=_read_risk("path"), describe=lambda a: f"Search {a.get('path', '.')} for {a['pattern']}"))
    reg.add(Tool("write_file", "Write text to a file. mode: create (new file only), overwrite, or append.",
                 params(["path", "content"], path=path, content={"type": "string"},
                        mode={"type": "string", "enum": ["create", "overwrite", "append"]}),
                 write_file, risk_fn=_write_risk,
                 describe=lambda a: f"{a.get('mode', 'create').capitalize()} file {a['path']} ({len(a.get('content', '')):,} chars)"))
    reg.add(Tool("make_dir", "Create a folder.", params(["path"], path=path), make_dir,
                 risk_fn=_read_risk("path"), describe=lambda a: f"Create folder {a['path']}"))
    reg.add(Tool("move_path", "Move or rename a file or folder.",
                 params(["src", "dst"], src=path, dst=path), move_path, Risk.CONFIRM,
                 describe=lambda a: f"Move {a['src']} to {a['dst']}"))
    reg.add(Tool("delete_path", "Delete a file or folder (sends it to the Recycle Bin).",
                 params(["path"], path=path), delete_path, risk_fn=_delete_risk, never_auto=True,
                 describe=lambda a: f"DELETE {a['path']} (to Recycle Bin)"))
