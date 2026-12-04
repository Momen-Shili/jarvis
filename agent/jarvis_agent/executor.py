"""Execute desktop actions on macOS or Windows.

The action set (shared by every LLM provider), each with an optional ``intent``
argument and coordinates on a 0-999 grid over the screenshot sent:

    click, double_click, triple_click, middle_click, right_click,
    mouse_down, mouse_up, move           (x, y)
    type                                 (text, press_enter=False)
    drag_and_drop                        (start_x, start_y, end_x, end_y)
    wait                                 (seconds=1)
    press_key / key_down / key_up        (key)
    hotkey                               (keys: list[str])
    take_screenshot                      ()
    scroll                               (x, y, direction, magnitude_in_pixels=300)
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

from .actions import KEY_NAMES, MODIFIER_NAMES, Hands
from .geometry import Frame
from .llm.base import ToolCall

log = logging.getLogger("jarvis.executor")

GRID = 1000

COMPUTER_ACTIONS = {
    "click", "double_click", "triple_click", "middle_click", "right_click",
    "mouse_down", "mouse_up", "move", "type", "drag_and_drop", "wait",
    "press_key", "key_down", "key_up", "hotkey", "take_screenshot", "scroll",
}

# Web/Playwright-style key names the model uses -> our key names.
KEY_ALIASES = {
    # "cmd" = the platform's shortcut modifier (Command on macOS, Ctrl on Windows);
    # "win" = the Windows/Super key (Command on macOS).
    "command": "cmd", "cmd": "cmd",
    "meta": "win", "super": "win", "win": "win", "windows": "win", "os": "win", "lwin": "win",
    "control": "ctrl", "ctrl": "ctrl",
    "alt": "alt", "option": "alt", "opt": "alt",
    "shift": "shift", "fn": "fn",
    "enter": "return", "return": "return",
    "backspace": "backspace",  # the macOS "delete" key
    "delete": "forwarddelete", "del": "forwarddelete",
    "escape": "escape", "esc": "escape",
    "tab": "tab", "space": "space", " ": "space", "spacebar": "space",
    "arrowleft": "left", "arrowright": "right", "arrowup": "up", "arrowdown": "down",
    "left": "left", "right": "right", "up": "up", "down": "down",
    "pageup": "pageup", "pagedown": "pagedown", "home": "home", "end": "end",
}


def normalize_key(key: str) -> str:
    k = key.strip()
    low = k.lower().replace("_", "").replace(" ", "") if len(k) > 1 else k.lower()
    if low in KEY_ALIASES:
        return KEY_ALIASES[low]
    if low in KEY_NAMES or low in MODIFIER_NAMES:
        return low
    raise ValueError(f"unknown key {key!r}")


class ActionError(Exception):
    pass


@dataclass
class ExecContext:
    frame: Frame  # geometry of the screenshot the model was looking at
    hands: Hands
    sleep: Callable[[float], None] = time.sleep


def to_global(frame: Frame, x: Any, y: Any) -> tuple[float, float]:
    try:
        nx = min(max(float(x), 0.0), GRID - 1)
        ny = min(max(float(y), 0.0), GRID - 1)
    except (TypeError, ValueError):
        raise ActionError(f"bad coordinates x={x!r} y={y!r}")
    return frame.normalized_to_global(nx, ny, GRID)


def execute_computer_action(call: ToolCall, ctx: ExecContext) -> dict[str, Any]:
    """Run one predefined desktop action. Returns a small JSON-able result."""
    a, h, f = call.args, ctx.hands, ctx.frame
    name = call.name

    if name in ("click", "double_click", "triple_click", "middle_click", "right_click"):
        gx, gy = to_global(f, a.get("x"), a.get("y"))
        count = {"double_click": 2, "triple_click": 3}.get(name, 1)
        button = {"middle_click": "middle", "right_click": "right"}.get(name, "left")
        h.click(gx, gy, button=button, count=count)
        return {"clicked_at_points": [round(gx, 1), round(gy, 1)]}

    if name == "move":
        gx, gy = to_global(f, a.get("x"), a.get("y"))
        h.move_to(gx, gy)
        return {"cursor_at_points": [round(gx, 1), round(gy, 1)]}

    if name in ("mouse_down", "mouse_up"):
        if "x" in a and "y" in a:
            h.move_to(*to_global(f, a["x"], a["y"]))
        (h.mouse_down if name == "mouse_down" else h.mouse_up)("left")
        return {}

    if name == "drag_and_drop":
        sx, sy = to_global(f, a.get("start_x"), a.get("start_y"))
        ex, ey = to_global(f, a.get("end_x"), a.get("end_y"))
        h.drag(sx, sy, ex, ey)
        return {}

    if name == "type":
        text = str(a.get("text", ""))
        h.type_text(text)
        if a.get("press_enter"):
            h.press("return")
        return {"typed_chars": len(text)}

    if name == "press_key":
        key = str(a.get("key", ""))
        if "+" in key and len(key) > 1:
            h.key_combo("+".join(normalize_key(k) for k in key.split("+")))
        else:
            try:
                h.press(normalize_key(key))
            except ValueError:
                if len(key) == 1:  # a symbol with no fixed key code
                    h.type_text(key)
                else:
                    raise
        return {}

    if name in ("key_down", "key_up"):
        k = normalize_key(str(a.get("key", "")))
        (h.key_down if name == "key_down" else h.key_up)(k)
        return {}

    if name == "hotkey":
        keys = a.get("keys") or []
        if isinstance(keys, str):
            keys = keys.split("+")
        names = [normalize_key(str(k)) for k in keys]
        mods = [k for k in names if k in MODIFIER_NAMES]
        rest = [k for k in names if k not in MODIFIER_NAMES]
        if len(rest) > 1:
            raise ActionError(f"hotkey with more than one non-modifier key: {keys}")
        h.key_combo("+".join(mods + (rest or [])))
        return {}

    if name == "scroll":
        if "x" in a and "y" in a:
            h.move_to(*to_global(f, a["x"], a["y"]))
        mag = int(a.get("magnitude_in_pixels", 300) or 300)
        direction = str(a.get("direction", "down")).lower()
        dx, dy = {"up": (0, mag), "down": (0, -mag), "left": (mag, 0), "right": (-mag, 0)}.get(direction, (0, 0))
        if (dx, dy) == (0, 0):
            raise ActionError(f"bad scroll direction {direction!r}")
        h.scroll(dx=dx, dy=dy)
        return {}

    if name == "wait":
        secs = min(max(float(a.get("seconds", 1) or 1), 0.0), 30.0)
        ctx.sleep(secs)
        return {"waited_s": secs}

    if name == "take_screenshot":
        return {}

    raise ActionError(f"unsupported action {name!r}")
