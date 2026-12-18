"""Browser tests against a small local test site, in a headless browser window.

Skipped when Playwright or a browser isn't installed. Nothing here touches the internet or
JARVIS's own browser profile.
"""

from __future__ import annotations

import random
import time
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import Guard, ToolContext, build_registry
from jarvis.tools import wordle
from jarvis.tools.browser import BROWSER, CIRCLES

WORDS = Path(wordle.__file__).with_name("words5.txt")

PAGES = {
    "/test.html": """<!doctype html><title>Test page</title><h1>Shop of tests</h1>
<p>Intro text that stays.<a href="#c1">[1]</a> <a href="#e">edit</a> <a href="#n">Next page</a></p>
<button id="more" onclick="more()">Show more</button> <button id="noop">Does nothing</button>
<input id="q" placeholder="Search"><div id="out"></div>
<div role="img" aria-label="1st letter, S, absent" style="width:30px;height:30px">S</div>
<script>
let clicks = 0;
function more() {
  const p = document.createElement('p'); p.textContent = 'Extra text ' + (++clicks); out.appendChild(p);
  if (clicks === 1) { const b = document.createElement('button'); b.textContent = 'Hide'; out.appendChild(b); }
}
window.keys = []; document.addEventListener('keydown', e => keys.push(e.key));
window.pressed = 0; noop.addEventListener('click', () => pressed++);
</script>""",
    "/cookies.html": """<!doctype html><title>Cookies</title>
<div id="cb"><p>We use cookies to show you ads.</p>
<button onclick="window.choice='accept'; cb.remove()">Accept all</button>
<button onclick="window.choice='reject'; cb.remove()">Reject all</button></div><p>Welcome to the news.</p>""",
    "/framed.html": """<!doctype html><title>Framed</title><p>Article</p>
<iframe src="/consent/frame.html" style="width:400px;height:200px"></iframe>""",
    "/consent/frame.html": """<!doctype html><p>We and our partners use cookies.</p>
<button onclick="parent.choice='accept'">Accept</button><button onclick="parent.choice='reject'">Reject all</button>""",
    # Like BBC: a consent frame in a modal on top that blocks the page, and the site's own bar beneath.
    "/stacked.html": """<!doctype html><title>Weather</title><p>Tomorrow: high 5, low -4.</p>
<div id="bar"><p>We use cookies on our site.</p><button onclick="window.choice='accept'; bar.remove()">Accept additional cookies</button>
<button onclick="window.choice='reject'; bar.remove()">Reject additional cookies</button></div>
<div id="modal" role="dialog" aria-modal="true" style="position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:9">
<iframe src="/privacy-mgmt/message.html" style="width:500px;height:250px;margin:100px auto;display:block"></iframe></div>""",
    "/privacy-mgmt/message.html": """<!doctype html><h2>Let us know you agree to advertising cookies</h2>
<button onclick="parent.choiceAds='accept'; parent.modal.remove()">I agree</button>
<button onclick="parent.choiceAds='reject'; parent.modal.remove()">I do not agree</button><button>Manage options</button>""",
    "/popup.html": """<!doctype html><title>Pop-up</title><p>Article text.</p>
<dialog open><p>Sign up for our newsletter</p><button onclick="this.closest('dialog').close()">Close</button></dialog>""",
    # A stand-in for the real Wordle page: cookies, a Play screen, instructions, then the board.
    "/games/wordle/index.html": """<!doctype html><title>Wordle</title>
<style>.tile{display:inline-block;width:40px;height:40px;margin:2px;border:1px solid #777;text-align:center;font:24px/40px sans-serif}
.flip{animation:flip 150ms linear}@keyframes flip{from{transform:rotateX(0)}to{transform:rotateX(80deg)}}
#cb{position:fixed;bottom:0;left:0;right:0;background:#eee}</style>
<div id="cb"><p>We use cookies.</p><button onclick="cb.remove()">Accept all</button><button onclick="window.rejected=1; cb.remove()">Reject all</button></div>
<div id="welcome"><h1>Wordle</h1><button onclick="welcome.remove(); help.show(); board.hidden=false">Play</button></div>
<dialog id="help"><p>How To Play</p><button aria-label="Close" onclick="help.close()">X</button></dialog>
<div id="board" hidden></div><div id="toasts"></div>
<div id="acct" role="dialog" aria-modal="true" hidden><p>Create a free account</p><button onclick="acct.hidden=true">Close</button></div>
<div id="fides" role="alertdialog" aria-modal="true" style="visibility:hidden;position:absolute;top:2400px"><button>Manage</button></div>
<script>
const q = new URLSearchParams(location.search), ANSWER = q.get('a'), REFUSE = (q.get('refuse') || '').split(',');
let words = null; window.tried = [];
fetch('/words.txt').then(r => r.text()).then(t => { words = new Set(t.split('\\n')); words.add(ANSWER); REFUSE.forEach(w => words.delete(w)); });
const rows = [];
for (let r = 0; r < 6; r++) {
  const row = document.createElement('div'); row.className = 'Row-module_row__abc'; row.setAttribute('role', 'group');
  row.setAttribute('aria-label', 'Row ' + (r + 1)); board.appendChild(row); rows.push(row);
  for (let c = 0; c < 5; c++) { const t = document.createElement('div'); t.className = 'tile'; t.setAttribute('role', 'img');
    t.dataset.testid = 'tile'; t.dataset.state = 'empty'; row.appendChild(t); }
}
let at = 0, cur = '', busy = false, over = false;
const draw = () => [...rows[at].children].forEach((t, i) => { t.textContent = cur[i] || ''; t.dataset.state = cur[i] ? 'tbd' : 'empty'; });
const toast = m => { const d = document.createElement('div'); d.className = 'Toast-module_toast'; d.textContent = m; toasts.appendChild(d); setTimeout(() => d.remove(), 700); };
function colours(g, a) {
  const out = [...'-----'], left = {};
  for (let i = 0; i < 5; i++) if (g[i] === a[i]) out[i] = 'g'; else left[a[i]] = (left[a[i]] || 0) + 1;
  for (let i = 0; i < 5; i++) if (out[i] === '-' && left[g[i]] > 0) { out[i] = 'y'; left[g[i]]--; }
  return out.join('');
}
async function submit() {
  window.tried.push(cur);
  if (!words.has(cur)) return toast('Not in word list');
  busy = true;
  const c = colours(cur, ANSWER), tiles = rows[at].children;
  for (let i = 0; i < 5; i++) {
    tiles[i].classList.add('flip'); await new Promise(r => setTimeout(r, 80));
    tiles[i].dataset.state = {g: 'correct', y: 'present', '-': 'absent'}[c[i]];
  }
  at++; cur = '';
  if (at === 1 && q.get('popup')) acct.hidden = false;  // the real site asks you to sign up mid-game
  if (c === 'ggggg' || at === 6) { over = true; toast(c === 'ggggg' ? 'Splendid' : ANSWER.toUpperCase()); }
  setTimeout(() => { busy = false; }, 150);
}
document.addEventListener('keydown', e => {
  if (busy || over || board.hidden || help.open || !acct.hidden || !words) return;
  if (e.key === 'Enter') return submit();
  if (e.key === 'Backspace') cur = cur.slice(0, -1); else if (/^[a-z]$/i.test(e.key) && cur.length < 5) cur += e.key.toLowerCase();
  draw();
});
</script>""",
}


class Site(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        # Read as text: a Windows clone can hold the list with CRLF line endings, and the page splits on "\n".
        body = WORDS.read_text(encoding="utf-8").encode() if path == "/words.txt" else PAGES.get(path, "").encode()
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/plain" if path.endswith(".txt") else "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def web(tmp_path_factory):
    pytest.importorskip("playwright.sync_api")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    tmp = tmp_path_factory.mktemp("browser")
    cfg = {**DEFAULTS, "browser": {"channel": "chrome", "headless": True}}
    ctx = ToolContext(workspace=tmp, allowed_roots=[tmp], data_dir=tmp / "data", cfg=cfg)
    try:
        BROWSER.get(ctx)
    except Exception as e:  # no browser on this machine
        server.shutdown()
        pytest.skip(f"no browser to test with: {e}")
    reg = build_registry(cfg)
    guard = Guard(ctx, lambda s: False, tmp / "data" / "actions.jsonl")
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield lambda name, **a: guard.run(reg.get(name), a), base, ctx
    BROWSER.close()
    server.shutdown()


def number(view: str, name: str) -> int:
    line = next(ln for ln in view.splitlines() if ln.startswith("[") and ln.endswith(name))
    return int(line[1:line.index("]")])


def test_after_a_step_only_changes_are_shown(web):
    run, base, _ = web
    BROWSER.new_request()
    first = run("browser_open", url=f"{base}/test.html")
    assert "CONTROLS:" in first and "Shop of tests" in first
    assert "1st letter, S, absent" in first  # labelled pictures (game tiles) read as text
    rows = [ln for ln in first.splitlines() if ln.startswith("[")]
    assert any(ln.endswith("] Next page") for ln in rows)
    assert not any(ln.endswith(("] [1]", "] edit")) for ln in rows)  # footnote and edit links aren't worth listing
    more, noop = number(first, "Show more"), number(first, "Does nothing")
    step = run("browser_click", number=more)
    assert "ONLY WHAT CHANGED" in step and "Hide" in step and "Extra text 1" in step
    assert "Shop of tests" not in step and "Does nothing" not in step  # unchanged things aren't repeated
    again = run("browser_click", number=more)  # numbers from the first view still work
    assert "Extra text 2" in again and "NEW CONTROLS" not in again
    assert "CONTROLS:" in run("browser_read")  # asking to look again shows everything
    for _ in range(3):
        assert "Nothing on the page changed." in run("browser_click", number=noop)
    assert run("browser_click", number=noop) == CIRCLES


def test_two_equal_rows_of_tiles_are_both_news(web):
    run, base, ctx = web
    BROWSER.new_request()
    page = BROWSER.get(ctx)
    page.goto(f"{base}/popup.html")
    page.evaluate('''() => { document.body.innerHTML = '<div id=b></div><button onclick="add()">Guess</button>';
      window.add = () => { const n = b.children.length + 1, g = document.createElement('div');
        g.setAttribute('role', 'group'); g.setAttribute('aria-label', 'Row ' + n);
        g.innerHTML = '<span role=img aria-label="1st letter, S, absent" style="display:inline-block;width:30px">S</span>';
        b.appendChild(g); }; add(); }''')
    view = run("browser_read")
    assert "Row 1: 1st letter, S, absent" in view
    step = run("browser_click", number=number(view, "Guess"))
    assert "Row 2: 1st letter, S, absent" in step and "Nothing" not in step


def test_the_same_word_is_not_typed_over_and_over(web):
    run, base, _ = web
    BROWSER.new_request()
    run("browser_open", url=f"{base}/test.html")
    assert "Pressed" in run("browser_keys", text="slate", enter=True)
    assert "Pressed" in run("browser_keys", text="slate", enter=True)
    assert "already typed exactly this twice" in run("browser_keys", text="slate", enter=True)


def test_keys_go_to_the_page_not_to_a_focused_button(web):
    run, base, _ = web
    BROWSER.new_request()
    view = run("browser_open", url=f"{base}/test.html")
    run("browser_click", number=number(view, "Does nothing"))  # leaves focus on that button
    run("browser_keys", text="hi", enter=True, backspaces=1)
    page = BROWSER.page
    assert page.evaluate("keys") == ["Backspace", "h", "i", "Enter"]
    assert page.evaluate("pressed") == 1  # Enter didn't press the focused button again
    assert "not a field" in run("browser_type", number=number(view, "Show more"), text="x")


@pytest.mark.parametrize("path", ["/cookies.html", "/framed.html"])
def test_optional_cookies_are_turned_down(web, path):
    run, base, _ = web
    BROWSER.new_request()
    BROWSER.declined.clear()
    view = run("browser_open", url=base + path)
    assert "Turned down optional cookies" in view
    assert BROWSER.page.evaluate("window.choice") == "reject"


def test_stacked_cookie_banners_are_both_turned_down(web):
    run, base, _ = web
    BROWSER.new_request()
    BROWSER.declined.clear()
    view = run("browser_open", url=f"{base}/stacked.html")
    assert "Turned down optional cookies" in view
    page = BROWSER.page
    assert page.evaluate("window.choiceAds") == "reject" and page.evaluate("window.choice") == "reject"


def test_pop_up_is_pointed_out(web):
    run, base, _ = web
    BROWSER.new_request()
    view = run("browser_open", url=f"{base}/popup.html")
    assert "A POP-UP COVERS THE PAGE. Click [" in view and "] Close to close it" in view


@pytest.mark.parametrize("answer,refuse,popup", [("crane", "", ""), ("vivid", "slate", "1")])
def test_play_wordle_solves_it(web, answer, refuse, popup):
    run, base, ctx = web
    BROWSER.new_request()
    BROWSER.get(ctx).goto(f"{base}/games/wordle/index.html?a={answer}&refuse={refuse}&popup={popup}")
    started = time.time()
    out = run("play_wordle")
    assert out.startswith(f"SOLVED in ") and answer.upper() in out, out
    assert time.time() - started < 25  # the invisible leftover cookie dialog doesn't count as a pop-up
    page = BROWSER.page
    assert page.evaluate("window.rejected") == 1  # it turned down the cookies on the way in
    if refuse:  # a word the game didn't know cost no guess
        assert page.evaluate("window.tried")[0] == refuse and refuse.upper() not in out


# ---- the Wordle solver, no browser needed ----------------------------------
def test_colours_match_the_game_for_repeated_letters():
    assert wordle.colours("speed", "abide") == "--y-y"
    assert wordle.colours("eerie", "there") == "y-y-g"
    assert wordle.colours("crane", "crane") == "ggggg"


def test_word_list_is_clean_and_complete():
    head, *lines = WORDS.read_text(encoding="utf-8").split("\n")
    found = [w for w in lines if w]
    assert all(len(w) == 5 and w.isalpha() and w.islower() for w in found) and len(set(found)) == len(found)
    everything, weight, _ = wordle.words()
    assert len(everything) == len(found) > 8000
    for w in ("about", "crane", "zesty", "knoll", "caulk", "fjord", "epoxy", "women"):
        assert w in weight
    assert weight["about"] == wordle.EVERYDAY and weight["zesty"] == wordle.OTHER and weight["hoots"] == wordle.PLAIN_S


def test_solver_wins_everyday_words_in_six():
    everything, weight, _ = wordle.words()
    everyday = [w for w in everything if weight[w] == wordle.EVERYDAY]
    for answer in random.Random(7).sample(everyday, 40):
        clues = []
        while not clues or clues[-1][1] != "ggggg":
            guess = wordle.choose(clues)
            clues.append((guess, wordle.colours(guess, answer)))
            assert len(clues) <= 6, (answer, clues)


def test_invented_guesses_fit_every_clue():
    clues = [("slate", "-g--g"), ("crone", "--y-g")]
    made = wordle.invent(clues, many=5)
    assert made and all(wordle.colours(g, w) == c for w in made for g, c in clues)


def test_browser_look_hands_a_picture_of_the_page(web):
    import base64

    run, base, ctx = web
    BROWSER.new_request()
    run("browser_open", url=f"{base}/test.html")
    ctx.image = None
    note = run("browser_look")
    assert note.startswith("Picture of the browser page") and "numbered" in note
    pic, ctx.image = ctx.image, None
    assert pic and pic["media_type"] == "image/jpeg" and 0 < pic["width"] <= 1280
    assert base64.b64decode(pic["data"])[:2] == b"\xff\xd8"
