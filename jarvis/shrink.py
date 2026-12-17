"""Shrinking what a tool printed before the brain reads it (the idea of rtk, "Rust Token Killer").

Command output is mostly noise for a language model: colour codes, progress bars redrawn a hundred
times, the same line over and over, pip's "Requirement already satisfied" for every package. Every
token of it slows the local model down and costs money on Claude. This keeps the meaning and drops the
noise, then, if it's still long, keeps the start and the end (where the error or the summary usually is)
and says how much was cut. Nothing is changed for short results.
"""

from __future__ import annotations

import json
import re

LIMIT = 4000  # characters a tool result may take in the conversation
# Tools whose output is a program's printout, squeezed freely. Others (a file read, a web page) are
# passed on word for word, only cut to length: JARVIS may write a file back from what it read.
NOISY = {"run_shell", "blender_run", "freecad_run", "business_call", "business_server", "documents_index",
         "system_status", "make_picture"}


def noisy(tool: str) -> bool:
    return tool in NOISY or "__" in tool  # plug-in tools (concat__export_video, ...) print logs and JSON
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[@-Z\\-_]")
BAR = re.compile(r"^\s*(?:[\w./ -]{0,60}\s)?[\[|]?[#=█━─▏▎▍▌▋▊▉▓▒░>\-\s.]{12,}[\]|]?\s*\d{1,3}(?:\.\d+)?\s*%.*$")
PERCENT_ONLY = re.compile(r"^\s*\d{1,3}(?:\.\d+)?\s*%\s*(?:[|#=█━▓▒░\-]+.*)?$")
BAR_RUN = re.compile(r"[━█▓▒░■#=]{10,}.*(?:\d\s*%|/s\b|eta\b|\d+/\d+)|^\s*[━─═]{10,}\s*$")
NOISE = [  # (pattern, what to call one line it stands for)
    (re.compile(r"^\s*Requirement already satisfied: "), "package already installed"),
    (re.compile(r"^\s*(?:Downloading|Collecting|Using cached) \S+"), "download line"),
    (re.compile(r"^\s*(?:Downloading|Extracting|Waiting|Verifying Checksum|Download complete|Pull complete|Already exists)\b.*$|^\s*[0-9a-f]{12}: (?:Pulling|Waiting|Downloading|Extracting|Verifying|Download complete|Pull complete|Already exists)"), "image layer line"),
    (re.compile(r"^\s*(?:npm (?:WARN|notice)|added \d+ packages)"), "npm notice"),
]


def _lines(text: str) -> list[str]:
    out = []
    for line in text.split("\n"):
        if "\r" in line:  # a line redrawn in place: only its last state was ever visible
            line = [p for p in line.split("\r") if p.strip()][-1:] or [""]
            line = line[0]
        out.append(line.rstrip())
    return out


def _compact_json(text: str) -> str | None:
    """Pretty-printed JSON (alone, or after one heading line) written without the indentation."""
    head, sep, rest = "", "", text
    if not text.lstrip().startswith(("{", "[")):
        head, sep, rest = text.partition("\n")
        if not rest.lstrip().startswith(("{", "[")) or len(head) > 300:
            return None
    try:
        data = json.loads(rest)
    except ValueError:
        return None
    small = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return (head + sep + small) if len(small) < len(rest) else None


def squeeze(text: str) -> str:
    """Drop the noise and keep everything that means something."""
    text = ANSI.sub("", text).replace("\t", "    ")
    out: list[str] = []
    counts: dict[str, int] = {}
    last, repeat, blank = None, 0, False

    def flush() -> None:
        nonlocal repeat
        if repeat:
            out.append(f"    (the line above {repeat} more time{'s' if repeat != 1 else ''})")
            repeat = 0

    for line in _lines(text):
        if BAR.match(line) or PERCENT_ONLY.match(line) or BAR_RUN.search(line):
            continue
        hit = next((name for pat, name in NOISE if pat.search(line)), None)
        if hit:
            counts[hit] = counts.get(hit, 0) + 1
            continue
        if not line.strip():
            if not blank and out:
                flush()
                out.append("")
            blank = True
            continue
        blank = False
        if line == last:
            repeat += 1
            continue
        flush()
        out.append(line)
        last = line
    flush()
    while out and not out[-1].strip():
        out.pop()
    for name, n in counts.items():
        plural = name.replace("package ", "packages ") if "package " in name else name + "s"
        out.append(f"[{n} {name if n == 1 else plural} left out]")
    return "\n".join(out)


def shrink(text: str, limit: int = LIMIT, squeezable: bool = True) -> str:
    """A tool's result made ready for the brain: short results as they are, long or noisy ones
    squeezed (when squeezable) and, if still too long, the start and the end with a note of what was
    cut in between."""
    if not isinstance(text, str):
        text = str(text)
    if not squeezable:
        small = text
    elif len(text) <= 600 and "\x1b" not in text and "\r" not in text:
        return text
    else:
        small = _compact_json(text) or squeeze(text)
    if len(small) <= limit:
        return small
    lines = small.split("\n")
    if len(lines) < 6:  # one enormous line (a web page, a JSON blob): cut by characters
        head, tail = small[: int(limit * 0.7)], small[-int(limit * 0.25):]
        return f"{head}\n[... {len(small) - len(head) - len(tail)} characters cut ...]\n{tail}"
    keep_head, keep_tail = int(limit * 0.6), int(limit * 0.35)
    head: list[str] = []
    size = 0
    for line in lines:
        if size + len(line) + 1 > keep_head:
            break
        head.append(line[:keep_head])
        size += len(line) + 1
    tail: list[str] = []
    size = 0
    for line in reversed(lines[len(head):]):
        if size + len(line) + 1 > keep_tail:
            break
        tail.insert(0, line[-keep_tail:])
        size += len(line) + 1
    cut = len(lines) - len(head) - len(tail)
    return "\n".join(head + [f"[... {cut} line{'s' if cut != 1 else ''} cut ...]"] + tail)
