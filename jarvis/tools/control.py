"""Keyboard, mouse and screen control (pyautogui).

Safety: these ask first by default. pyautogui's fail-safe is on: slam the
mouse into any screen corner to abort a running sequence.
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


def mouse_click(ctx: ToolContext, x: int, y: int, button: str = "left", clicks: int = 1) -> str:
    _gui().click(x=int(x), y=int(y), button=button, clicks=int(clicks))
    return f"Clicked {button} at ({x}, {y})."


def screenshot(ctx: ToolContext) -> str:
    folder = ctx.workspace / "screenshots"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"screen-{time.strftime('%Y%m%d-%H%M%S')}.png"
    _gui().screenshot(str(path))
    w, h = _gui().size()
    return f"Saved screenshot ({w}x{h}) to {path}"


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
    reg.add(Tool("screenshot", "Take a screenshot and save it in the workspace.", params([]), screenshot))
