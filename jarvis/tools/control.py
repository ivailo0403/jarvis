"""Keyboard, mouse and screen control (pyautogui).

Safety: pyautogui's fail-safe is on: slam the mouse into any screen corner to
abort a running sequence.
"""

from __future__ import annotations

import time

from .registry import Registry, Risk, Tool, ToolContext, params


def _gui():
    import pyautogui

    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.05
    return pyautogui


def type_text(ctx: ToolContext, text: str) -> str:
    _gui().write(text, interval=0.01)
    return f"Typed {len(text)} characters."


def press_keys(ctx: ToolContext, keys: list[str]) -> str:
    _gui().hotkey(*keys)
    return f"Pressed {'+'.join(keys)}."


def _window_at(x: int, y: int) -> str:
    """Windows: the title of the window under a screen point, so a click that missed is noticed."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    root = user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT: the top-level window
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(root, buf, 256)
    return buf.value


def mouse_click(ctx: ToolContext, x: int, y: int, button: str = "left", clicks: int = 1) -> str:
    where = ""
    if ctx.is_windows:
        try:
            title = _window_at(x, y)
            where = f", on the window '{title}'" if title else ", on the desktop or a window without a title"
        except Exception:
            pass
    _gui().click(x=int(x), y=int(y), button=button, clicks=int(clicks))
    return f"Clicked {button} at ({x}, {y}){where}. If that's not the window you meant, the click missed."


def screenshot(ctx: ToolContext) -> str:
    from .pictures import picture, scale_note

    folder = ctx.workspace / "screenshots"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"screen-{time.strftime('%Y%m%d-%H%M%S')}.png"
    shot = _gui().screenshot()
    shot.save(str(path))
    ctx.image = picture(shot)
    w, h = shot.size
    return f"Screenshot of the whole screen ({w}x{h}), saved to {path}. {scale_note(ctx.image)}"


def register(reg: Registry) -> None:
    reg.add(Tool("type_text", "Type text into whatever window has focus.",
                 params(["text"], text={"type": "string"}), type_text, Risk.CONFIRM,
                 describe=lambda a: f"Type into the active window: {a['text'][:80]!r}"))
    reg.add(Tool("press_keys", "Press a key or shortcut, e.g. ['ctrl','s'] or ['win','d'] or ['enter'].",
                 params(["keys"], keys={"type": "array", "items": {"type": "string"}}), press_keys, Risk.CONFIRM,
                 describe=lambda a: f"Press {'+'.join(a['keys'])}"))
    reg.add(Tool("mouse_click", "Click the mouse at screen coordinates.",
                 params(["x", "y"], x={"type": "integer"}, y={"type": "integer"},
                        button={"type": "string", "enum": ["left", "right", "middle"]}, clicks={"type": "integer"}),
                 mouse_click, Risk.CONFIRM, describe=lambda a: f"{a.get('button', 'left')}-click at ({a['x']}, {a['y']})"))
    reg.add(Tool("screenshot", "Look at the whole screen: takes a screenshot, saves it in the workspace and shows it "
                 "to you as a picture (if your brain can see). Use it to check what is on screen or where to click.",
                 params([]), screenshot, describe=lambda a: "Look at the screen"))
