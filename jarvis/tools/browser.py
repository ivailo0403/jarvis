"""Browser control: JARVIS drives its own Chrome window (Playwright).

JARVIS sees a page as text plus a numbered list of things it can click or
type into, so it never has to guess screen coordinates. The window uses its
own profile in data/browser: log in to a site there once and it stays logged
in. (Chrome doesn't allow programs to drive your everyday profile.)

Browsing doesn't ask for permission. Two exceptions: a click on a buy/pay
button asks first, and passwords and card numbers are left for you to type.
"""

from __future__ import annotations

import re

from .registry import Registry, Risk, Tool, ToolContext, params

MAX_TEXT = 1800
MAX_ITEMS = 45

PAY = re.compile(
    r"\b(buy|pay|purchase|place (your )?order|order now|confirm order|complete order)\b"
    r"|\b(купи|плати|плащане|поръчай|завърши поръчката)\b", re.I)

# Lists what is visible in the window right now, and tags each control with a number.
SNAPSHOT_JS = r"""
([maxText, maxItems]) => {
  const W = innerWidth, H = innerHeight;
  const sel = 'a[href],button,input,textarea,select,summary,[role=button],[role=link],[role=tab],[role=menuitem],' +
    '[role=option],[role=checkbox],[role=radio],[role=switch],[role=combobox],[role=textbox],[role=searchbox],[contenteditable=true],[contenteditable=""]';
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const inView = r => r.width > 2 && r.height > 2 && r.bottom > 0 && r.right > 0 && r.top < H && r.left < W;
  const shown = el => { const s = getComputedStyle(el); return s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0'; };
  const onTop = (el, r) => {
    const x = Math.min(W - 1, Math.max(0, (Math.max(r.left, 0) + Math.min(r.right, W)) / 2));
    const y = Math.min(H - 1, Math.max(0, (Math.max(r.top, 0) + Math.min(r.bottom, H)) / 2));
    let t = document.elementFromPoint(x, y);
    while (t && t.shadowRoot) { const i = t.shadowRoot.elementFromPoint(x, y); if (!i || i === t) break; t = i; }
    for (let n = t; n; n = n.parentNode || n.host) if (n === el) return true;
    return !!t && el.contains(t);
  };
  const items = [], texts = [];
  let size = 0;
  const menu = (el, r) => !!el.closest('nav,header,footer,aside,[role=navigation],[role=banner]') || r.right < W * 0.18;
  const walk = root => {
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) walk(el.shadowRoot);
      el.removeAttribute('data-jarvis');
      const r = el.getBoundingClientRect();
      if (!inView(r) || !shown(el)) continue;
      if (el.matches(sel)) {
        if (el.disabled || el.type === 'hidden' || !onTop(el, r)) continue;
        const tag = el.tagName.toLowerCase(), role = el.getAttribute('role');
        const field = tag === 'textarea' || el.isContentEditable || ['textbox', 'searchbox', 'combobox'].includes(role) ||
          (tag === 'input' && !['button', 'submit', 'checkbox', 'radio', 'image', 'reset', 'file'].includes(el.type));
        const lab = el.labels && el.labels[0] ? el.labels[0].innerText : '';
        const img = el.querySelector && el.querySelector('img[alt]');
        const name = clean(el.getAttribute('aria-label') || lab || (field ? '' : el.innerText) || el.placeholder ||
          el.title || (img && img.alt) || (field ? el.name : el.value)).slice(0, 70);
        if (!name && !field) continue;
        const secret = el.type === 'password' || /^cc-/.test(el.autocomplete || '');
        const kind = field ? 'field' : tag === 'select' ? 'list' : (tag === 'a' || role === 'link') ? 'link' :
          ['checkbox', 'radio'].includes(el.type || role) ? 'checkbox' : 'button';
        items.push({ el, menu: !field && menu(el, r), kind, name, secret, value: field && !secret ? clean(el.value || (el.isContentEditable ? el.innerText : '')).slice(0, 40) : '' });
      }
    }
    // Text in reading order. Pieces side by side stay on one line, so "Star" and "43.7k" belong together.
    const tw = document.createTreeWalker(root, NodeFilter.SHOW_TEXT), range = document.createRange();
    let last = null;
    while (size < maxText && tw.nextNode()) {
      const t = clean(tw.currentNode.data), p = tw.currentNode.parentElement;
      if (!t || !p || ['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(p.tagName)) continue;
      range.selectNodeContents(tw.currentNode);
      const r = range.getBoundingClientRect();
      if (!inView(r) || !shown(p) || !onTop(p, r)) continue;
      const joined = last && Math.abs((r.top + r.bottom) / 2 - (last.top + last.bottom) / 2) < 8 && r.left - last.right < 14 && r.left >= last.left;
      if (joined) texts[texts.length - 1] += ' ' + t; else texts.push(t);
      size += t.length; last = r;
    }
  };
  walk(document);
  // Page content first, then at most 12 menu links, so menus can't crowd out what matters.
  const main = items.filter(i => !i.menu), menus = items.filter(i => i.menu);
  const keep = [...main.slice(0, maxItems - Math.min(12, menus.length)), ...menus.slice(0, 12)];
  keep.forEach((i, k) => { i.n = k + 1; i.el.setAttribute('data-jarvis', String(i.n)); delete i.el; });
  const vids = [...document.querySelectorAll('video')].map(v => [v, v.getBoundingClientRect()])
    .filter(([v, r]) => inView(r) && r.width * r.height > W * H * 0.12);
  const media = !vids.length ? '' : vids.some(([v]) => !v.paused && !v.ended) ? 'playing' : 'paused';
  const d = document.scrollingElement || document.documentElement;
  return { items: keep, more: items.length - keep.length, media, text: texts.join('\n').slice(0, maxText), below: d.scrollHeight - d.scrollTop - H > 40 };
}
"""


class Browser:
    def __init__(self) -> None:
        self.pw = self.context = self.page = None
        self.items: dict[int, dict] = {}
        self.tries: dict[tuple, int] = {}  # same step on the same page, counted per request

    def _alive(self) -> bool:
        try:
            return self.context is not None and bool(self.context.pages) and self.context.pages[0].title() is not None
        except Exception:
            return False

    def get(self, ctx: ToolContext):
        """The page JARVIS is on. Opens the window the first time, or again if you closed it."""
        if not self._alive():
            self.close()
            from playwright.sync_api import sync_playwright

            cfg = ctx.cfg.get("browser") or {}
            self.pw = sync_playwright().start()
            opts = dict(headless=bool(cfg.get("headless", False)), no_viewport=True, args=["--start-maximized"])
            profile = str(ctx.data_dir / "browser")
            channel = cfg.get("channel", "chrome")
            try:
                try:
                    self.context = self.pw.chromium.launch_persistent_context(profile, channel=channel, **opts)
                except Exception as e:
                    if "is not found" not in str(e):
                        raise
                    # Chrome isn't installed: use Playwright's own Chromium (playwright install chromium)
                    self.context = self.pw.chromium.launch_persistent_context(profile, **opts)
            except Exception as e:
                self.close()
                if "existing browser session" in str(e) or "already in use" in str(e):
                    raise RuntimeError("JARVIS's browser window is already open in another JARVIS program. Close that one first.") from None
                raise
            self.context.set_default_timeout(8000)
            self.context.on("page", self._use)  # links that open a new tab: follow them there
            self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        if self.page is None or self.page.is_closed():
            self.page = self.context.pages[-1]
        return self.page

    def too_often(self, step: str, limit: int) -> bool:
        """Stops the model from going round in circles. Agent.ask() clears the counts."""
        key = (self.page.url.split("#")[0], step)
        self.tries[key] = self.tries.get(key, 0) + 1
        return self.tries[key] > limit

    def _use(self, page) -> None:
        self.page = page

    def close(self) -> None:
        for thing, how in ((self.context, "close"), (self.pw, "stop")):
            try:
                if thing is not None:
                    getattr(thing, how)()
            except Exception:
                pass
        self.pw = self.context = self.page = None
        self.items = {}

    def view(self, ctx: ToolContext, note: str = "") -> str:
        page = self.get(ctx)
        try:
            page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:
            pass
        page.wait_for_timeout(700)  # let pages that build themselves with scripts settle
        try:
            page.wait_for_load_state("networkidle", timeout=2500)
        except Exception:
            pass
        page = self.get(ctx)  # a click may have opened a new tab meanwhile
        for attempt in range(3):
            try:
                snap = page.evaluate(SNAPSHOT_JS, [MAX_TEXT, MAX_ITEMS])
                break
            except Exception:  # the page navigated while being read
                if attempt == 2:
                    raise
                page.wait_for_timeout(800)
        self.items = {i["n"]: i for i in snap["items"]}
        rows = [f"[{i['n']}] {i['kind']}: {i['name']}" + (f" = {i['value']!r}" if i["value"] else "") for i in snap["items"]]
        tail = [f"VIDEO ON PAGE: {snap['media']}"] if snap["media"] else []
        if snap["more"]:
            tail.append(f"({snap['more']} more controls not listed)")
        if snap["below"]:
            tail.append("(more below: use browser_scroll)")
        return "\n".join(filter(None, [note, f"PAGE: {page.title()[:100]}\nURL: {page.url[:200]}", "CONTROLS:", *rows,
                                       "TEXT:", snap["text"], *tail]))

    def target(self, ctx: ToolContext, number: int):
        page = self.get(ctx)
        if int(number) not in self.items:
            return None
        return page.locator(f'[data-jarvis="{int(number)}"]').first


BROWSER = Browser()
CIRCLES = "You already did this several times on this page. Stop repeating it: use browser_find, or tell the user you couldn't find it."
STALE = "There is no control with that number on the page now. Call browser_read and use a number from its list."


def _name(args: dict) -> str:
    item = BROWSER.items.get(int(args.get("number", 0)))
    return item["name"] if item and item["name"] else f"control {args.get('number')}"


def _web_seen(ctx: ToolContext) -> None:
    ctx.web_seen = True  # from now on shell commands ask first: a page could have planted one


def browser_open(ctx: ToolContext, url: str) -> str:
    if not re.match(r"https?://", url, re.I):
        if re.match(r"[a-z][a-z0-9+.-]*:(?!\d)", url, re.I):
            return "Only http and https addresses can be opened."
        url = "https://" + url
    _web_seen(ctx)
    page = BROWSER.get(ctx)
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    page.bring_to_front()
    return BROWSER.view(ctx)


def browser_read(ctx: ToolContext) -> str:
    _web_seen(ctx)
    return BROWSER.view(ctx)


def browser_click(ctx: ToolContext, number: int) -> str:
    el = BROWSER.target(ctx, number)
    if el is None:
        return STALE
    name = _name({"number": number})
    if BROWSER.too_often(f"click {name}", 3):
        return CIRCLES
    el.click()
    return BROWSER.view(ctx, f"Clicked {name!r}.")


def browser_type(ctx: ToolContext, number: int, text: str, enter: bool = False) -> str:
    el = BROWSER.target(ctx, number)
    if el is None:
        return STALE
    if BROWSER.items[int(number)]["secret"]:
        return "That is a password or card field. Ask the user to type it themselves in the browser window."
    if el.evaluate("e => e.tagName") == "SELECT":
        el.select_option(label=text)
    else:
        el.fill(text)
    if enter:
        el.press("Enter")
    return BROWSER.view(ctx, f"Typed into {_name({'number': number})!r}.")


def browser_find(ctx: ToolContext, words: str) -> str:
    """Search the whole page, also the parts that aren't on screen."""
    _web_seen(ctx)
    page = BROWSER.get(ctx)
    wanted = [w for w in re.findall(r"\w+", words.lower()) if len(w) > 2] or [words.lower()]
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in page.evaluate("document.body ? document.body.innerText : ''").splitlines()]
    scored = []
    for i, ln in enumerate(lines):
        low = ln.lower()
        hits = sum(w in low for w in wanted)
        if hits:
            scored.append((-hits, -min(len(ln), 200), i, low))
    out = []
    for _, _, i, low in sorted(scored)[:6]:
        at = max(0, min(low.find(w) for w in wanted if w in low) - 120)
        out.append("- " + lines[i][at:at + 400])
    return "\n".join([f"Found on {page.url[:150]}:", *out]) if out else f"'{words}' is not on this page."


def browser_video(ctx: ToolContext, action: str) -> str:
    page = BROWSER.get(ctx)
    state = page.evaluate("""async action => {
      const area = v => { const r = v.getBoundingClientRect(); return r.width * r.height; };
      const v = [...document.querySelectorAll('video')].sort((a, b) => area(b) - area(a))[0];
      if (!v) return 'none';
      if (action === 'pause') v.pause(); else { v.play().catch(() => {}); await new Promise(r => setTimeout(r, 700)); }  // play() itself can wait forever
      return v.paused ? 'paused' : v.readyState < 2 ? 'empty' : 'playing';
    }""", action)
    if state in ("none", "empty"):
        return "No video is loaded on this page. Click a video in the list first."
    return f"The video is now {state}."


def browser_scroll(ctx: ToolContext, direction: str = "down") -> str:
    page = BROWSER.get(ctx)
    if BROWSER.too_often("scroll", 6):
        return CIRCLES
    page.keyboard.press("PageUp" if direction == "up" else "PageDown")
    return BROWSER.view(ctx)


def browser_back(ctx: ToolContext) -> str:
    BROWSER.get(ctx).go_back(wait_until="domcontentloaded")
    return BROWSER.view(ctx)


def register(reg: Registry) -> None:
    num = {"type": "integer", "description": "the [number] from the latest CONTROLS list"}
    reg.add(Tool("browser_open", "Open a website in the browser you control. Returns the page text and numbered controls. "
                 "To search the web, open https://duckduckgo.com/?q=your+words (Google blocks automated searches)",
                 params(["url"], url={"type": "string"}), browser_open, describe=lambda a: f"Browse to {a['url']}"))
    reg.add(Tool("browser_read", "Look at the current browser page again: its text and numbered controls.",
                 params([]), browser_read, describe=lambda a: "Read the page"))
    reg.add(Tool("browser_click", "Click a control on the current browser page by its number.",
                 params(["number"], number=num), browser_click,
                 risk_fn=lambda a, c: Risk.CONFIRM if PAY.search(_name(a)) else Risk.SAFE, never_auto=True,
                 describe=lambda a: f"Click '{_name(a)}' in the browser"))
    reg.add(Tool("browser_type", "Type into a field on the current browser page, or choose from a list. enter=true submits it.",
                 params(["number", "text"], number=num, text={"type": "string"}, enter={"type": "boolean"}), browser_type,
                 describe=lambda a: f"Type into '{_name(a)}': {a['text'][:80]!r}"))
    reg.add(Tool("browser_find", "Find facts on the current browser page by a few keywords. Searches the whole page, "
                 "so use this instead of scrolling to look something up.",
                 params(["words"], words={"type": "string"}), browser_find, describe=lambda a: f"Look for '{a['words']}' on the page"))
    reg.add(Tool("browser_video", "Play or pause the video on the current browser page.",
                 params(["action"], action={"type": "string", "enum": ["play", "pause"]}), browser_video,
                 describe=lambda a: f"{a['action'].capitalize()} the video"))
    reg.add(Tool("browser_scroll", "Scroll the current browser page one screen up or down.",
                 params([], direction={"type": "string", "enum": ["down", "up"]}), browser_scroll,
                 describe=lambda a: f"Scroll {a.get('direction', 'down')}"))
    reg.add(Tool("browser_back", "Go back to the previous browser page.", params([]), browser_back,
                 describe=lambda a: "Go back a page"))