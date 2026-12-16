"""Plays the New York Times Wordle in JARVIS's browser window.

A language model sees words as whole pieces, not letters, so it is poor at
Wordle. This reads the tile colours from the page and picks real words from
words5.txt that fit every clue.
"""

from __future__ import annotations

import math
import re
import time
from collections import Counter
from functools import lru_cache
from pathlib import Path

from .browser import BROWSER
from .registry import Registry, Tool, ToolContext, params

URL = "https://www.nytimes.com/games/wordle/index.html"
FIRST = ("slate", "crone", "trail")  # openers, in order of preference
MARK = {"correct": "g", "present": "y", "absent": "-"}
EVERYDAY, OTHER, PLAIN_S = 1.0, 0.15, 0.02  # how likely a word of each kind is to be the answer

# The tiles as rows of [letter, state], whether a pop-up is open, and any message the game shows.
# A pop-up counts only if it can actually be seen: NYT leaves its cookie banner in the page after
# "Reject all" as an invisible dialog below the window, which used to stall the game for 45 s.
BOARD_JS = """() => {
  const seen = d => {
    if (!d.getClientRects().length || d.closest('[aria-hidden=true]')) return false;
    const s = getComputedStyle(d), r = d.getBoundingClientRect();
    return s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0.05 && r.width > 0 && r.height > 0 &&
      r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth;
  };
  return {
    rows: [...document.querySelectorAll('[class*="Row-module_row"]')].filter(r => r.getClientRects().length).map(r =>
      [...r.querySelectorAll('[data-testid=tile]')].map(t => [t.innerText.trim().toLowerCase(), t.dataset.state])).filter(r => r.length === 5).slice(0, 6),
    popup: [...document.querySelectorAll('dialog[open],[aria-modal=true],[role=dialog],[role=alertdialog]')].some(d => seen(d) && d.querySelector('button')),
    said: [...document.querySelectorAll('[class*="Toast"],[role=alert],[aria-live]')].map(e => e.innerText.trim()).filter(Boolean).join(' ').slice(0, 200)
  };
}"""


@lru_cache(maxsize=1)
def words() -> tuple[tuple[str, ...], dict[str, float], tuple[str, ...]]:
    """All words (likeliest answers first), how likely each one is, and good words for narrowing down."""
    head, *rest = (Path(__file__).parent / "words5.txt").read_text(encoding="utf-8").split("\n")
    everything = tuple(w for w in rest if w)
    first, last = int(re.search(r"first (\d+)", head).group(1)), int(re.search(r"last (\d+)", head).group(1))
    weight = {w: EVERYDAY if i < first else PLAIN_S if i >= len(everything) - last else OTHER for i, w in enumerate(everything)}
    # Probes: everyday words made of five different, frequent letters.
    freq = Counter(c for w in everything[:first] for c in set(w))
    probes = sorted((w for w in everything[:first] if len(set(w)) == 5), key=lambda w: -sum(freq[c] for c in w))
    return everything, weight, tuple(probes[:400])


def colours(guess: str, answer: str) -> str:
    """What Wordle shows for this guess: g = right place, y = elsewhere, - = not in the word."""
    out = ["-"] * 5
    left: dict[str, int] = {}
    for i in range(5):
        if guess[i] == answer[i]:
            out[i] = "g"
        else:
            left[answer[i]] = left.get(answer[i], 0) + 1
    for i in range(5):
        if out[i] == "-" and left.get(guess[i], 0) > 0:
            out[i] = "y"
            left[guess[i]] -= 1
    return "".join(out)


def fits(clues: list[tuple[str, str]]) -> list[str]:
    return [w for w in words()[0] if all(colours(g, w) == c for g, c in clues)]


def choose(clues: list[tuple[str, str]], banned: frozenset[str] | set[str] = frozenset(), only_fitting: bool = False) -> str | None:
    """The word that should narrow things down most. None when no known word fits."""
    return _choose(tuple(clues), frozenset(banned), only_fitting)


@lru_cache(maxsize=512)
def _choose(clues: tuple, banned: frozenset, only_fitting: bool) -> str | None:
    everything, weight, probes = words()
    if not clues:
        return next((w for w in FIRST if w not in banned), None)
    left = [w for w in fits(list(clues)) if w not in banned]
    if len(left) <= 2 or len(clues) >= 5:
        return left[0] if left else None
    sample = left[:300]
    extra = () if only_fitting else probes if len(sample) > 60 else everything[:2500]
    best, best_cost = None, 0.0
    for guess in dict.fromkeys([*sample, *(w for w in extra if w not in banned)]):
        groups: dict[str, float] = {}
        for answer in sample:
            c = colours(guess, answer)
            groups[c] = groups.get(c, 0.0) + weight[answer]
        cost = sum(v * v for v in groups.values()) - (weight[guess] if "ggggg" in groups else 0.0)  # a guess that could be right is better
        if best is None or cost < best_cost:
            best, best_cost = guess, cost
    return best


def _possible(clues: tuple, pos: int, ch: str) -> bool:
    """Can letter `ch` stand at position `pos`, judging each clue on its own?"""
    for g, c in clues:
        if c[pos] == "g" and g[pos] != ch or c[pos] != "g" and g[pos] == ch:
            return False
        if ch in g and all(c[i] == "-" for i in range(5) if g[i] == ch):
            return False  # grey everywhere it was tried: not in the word at all
    return True


def invent(clues: list[tuple[str, str]], banned: set[str] | frozenset[str] = frozenset(), many: int = 8) -> list[str]:
    """No known word fits: the likeliest-looking letter strings that fit every clue. Wordle turns down
    strings that aren't words without using up a guess, so trying them costs only a moment."""
    everything = words()[0]
    pairs: Counter = Counter()
    for w in everything[:5000]:
        pairs.update(zip("^" + w, w + "$"))
    beam = [("", 0.0)]
    for pos in range(5):
        beam = sorted(((s + ch, score + math.log(pairs[(s[-1] if s else "^", ch)] + 0.1))
                       for s, score in beam for ch in "abcdefghijklmnopqrstuvwxyz" if _possible(tuple(clues), pos, ch)),
                      key=lambda x: -x[1])[:600]
    ranked = sorted(beam, key=lambda x: -(x[1] + math.log(pairs[(x[0][-1], "$")] + 0.1)))
    return [s for s, _ in ranked if s not in banned and all(colours(g, s) == c for g, c in clues)][:many]


# ---- the game in the browser -------------------------------------------------
WAY = ("Continue to Wordle", "Play", "Close", "Not now")  # buttons between the site and the board
NOT_A_WORD = re.compile(r"not in word list|not a word", re.I)
HARD_MODE = re.compile(r"must (be|contain|use)|letter .* must", re.I)


def _clear_the_way(page, longest: float = 45) -> dict | None:
    """Cookie question, Play button, ad, instructions, account pop-ups: get past them to the board."""
    end = time.monotonic() + longest
    while time.monotonic() < end:
        reject = page.get_by_role("button", name="Reject all", exact=True).first  # optional cookies: no
        try:
            if reject.is_visible():
                reject.click(timeout=1500)
                page.wait_for_timeout(300)
        except Exception:
            pass
        board = page.evaluate(BOARD_JS)
        if len(board["rows"]) == 6 and not board["popup"]:
            return board
        for name in WAY:
            button = page.get_by_role("button", name=name, exact=True).first
            try:
                if button.is_visible():
                    button.click(timeout=1500)
                    break
            except Exception:  # it went away, or something still covers it
                continue
        page.wait_for_timeout(400)
    return None


def _quiet(page, longest: float = 2.5) -> None:
    """Wait for the tiles to stop flipping: the game ignores keys while they turn."""
    end = time.monotonic() + longest
    while time.monotonic() < end:
        if not page.evaluate("() => document.getAnimations().filter(a => a.playState === 'running' && "
                             "isFinite(a.effect.getComputedTiming().endTime)).length"):
            return
        page.wait_for_timeout(100)


def _enter(page, guess: str, row: int) -> tuple[str, dict]:
    """Types a guess into its row and presses Enter. Returns ("scored" | "refused" | "stuck", board)."""
    for _ in range(3):
        for _ in range(5):  # clear leftover letters from an unfinished guess
            page.keyboard.press("Backspace")
        page.keyboard.type(guess, delay=35)
        board = page.evaluate(BOARD_JS)
        if "".join(c for c, _ in board["rows"][row]) == guess:
            break
        _quiet(page)  # keys went missing while something moved: try again
    else:
        return "stuck", board
    page.keyboard.press("Enter")
    end, again = time.monotonic() + 7, False
    while time.monotonic() < end:
        page.wait_for_timeout(150)
        board = page.evaluate(BOARD_JS)
        states = [s for _, s in board["rows"][row]]
        if all(s in MARK for s in states):
            _quiet(page)
            return "scored", page.evaluate(BOARD_JS)
        if NOT_A_WORD.search(board["said"]) or HARD_MODE.search(board["said"]):
            for _ in range(20):  # let the message go, so it isn't read again for the next word
                page.wait_for_timeout(150)
                if not page.evaluate(BOARD_JS)["said"]:
                    break
            return "refused", board
        if not again and time.monotonic() > end - 4 and not any(s in MARK for s in states):
            page.keyboard.press("Enter")  # once in a while the first Enter is missed
            again = True
    return "stuck", board


def _clues(rows: list) -> list[tuple[str, str]]:
    return [("".join(c for c, _ in r), "".join(MARK[s] for _, s in r)) for r in rows if all(s in MARK for _, s in r)]


def _report(clues: list[tuple[str, str]], end: str) -> str:
    return "\n".join([end, "Guesses (g = right place, y = wrong place, - = not in the word):",
                      *(f"{i}. {g.upper()} {c}" for i, (g, c) in enumerate(clues, 1))])


BLOCKED = ("Something on the page stopped the game taking my keys. Close what is in the way with browser_click, "
           "then call play_wordle again. Never type Wordle guesses yourself. The page shows:")


def play_wordle(ctx: ToolContext) -> str:
    ctx.web_seen = True
    page = BROWSER.get(ctx)
    if "/games/wordle" not in page.url:
        page.goto(URL, wait_until="domcontentloaded", timeout=30000)
    page.bring_to_front()
    BROWSER.forget()  # the next look at the page should be a full one
    board = _clear_the_way(page)
    if board is None:  # one fresh start before giving up: a reload often drops a stuck overlay
        page.goto(URL, wait_until="domcontentloaded", timeout=30000)
        board = _clear_the_way(page, 25)
    if board is None:
        return BROWSER.view(ctx, "Couldn't reach the Wordle board. Close what is in the way with browser_click, then call "
                            "play_wordle again. Never type Wordle guesses yourself. The page shows:", full=True)
    clues = _clues(board["rows"])
    if clues and clues[-1][1] == "ggggg":
        return _report(clues, "Today's Wordle is already solved.")
    banned: set[str] = set()
    hard = made_up = False
    cleared = 0
    while len(clues) < 6:
        if page.evaluate(BOARD_JS)["popup"]:  # pop-ups can turn up in the middle of a game too
            if cleared >= 3 or _clear_the_way(page, 15) is None:
                return BROWSER.view(ctx, _report(clues, BLOCKED), full=True)
            cleared += 1
        guess = choose(clues, banned, only_fitting=hard)
        if guess is None:
            options = invent(clues, banned)
            if not options or len(banned) > 30:
                return _report(clues, "I know no word that fits these clues, so I stopped. Ask the user for an idea.")
            guess, made_up = options[0], True
        outcome, board = _enter(page, guess, len(clues))
        if outcome == "stuck":
            if cleared < 3 and _clear_the_way(page, 15) is not None:  # something got in the way: clear it, try again
                cleared += 1
                continue
            return BROWSER.view(ctx, _report(clues, BLOCKED), full=True)
        if outcome == "refused":
            banned.add(guess)
            hard = hard or bool(HARD_MODE.search(board["said"]))
            continue
        clues = _clues(board["rows"])
        if clues and clues[-1][1] == "ggggg":
            return _report(clues, f"SOLVED in {len(clues)} of 6: the word is {clues[-1][0].upper()}." +
                           (" (It wasn't in my word list: I worked it out letter by letter.)" if made_up else ""))
    return _report(clues, "NOT SOLVED: all 6 guesses are used.")


def register(reg: Registry) -> None:
    reg.add(Tool("play_wordle", "Play today's New York Times Wordle in the browser, from opening the site to the last guess. "
                 "Gets past cookies, ads and pop-ups, and continues a game already started. Use it for any request to play Wordle.",
                 params([]), play_wordle, describe=lambda a: "Play Wordle"))
