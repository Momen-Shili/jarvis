"""Pure Windows helpers (importable and testable on any OS): virtual-key codes for
Jarvis key names and SendInput absolute-coordinate math."""

from __future__ import annotations

from ..geometry import Rect

VK: dict[str, int] = {
    **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz"},
    **{d: ord(d) for d in "0123456789"},
    # US-layout OEM keys
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
    "return": 0x0D, "tab": 0x09, "space": 0x20, "backspace": 0x08, "escape": 0x1B,
    "forwarddelete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}

# Keys that need KEYEVENTF_EXTENDEDKEY so they are not read as numpad keys.
EXTENDED = {0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x5B, 0xA3, 0xA5}

_MODS = {"cmd": 0xA2, "ctrl": 0xA2, "alt": 0xA4, "shift": 0xA0, "win": 0x5B}

# Everything Jarvis may hold, for the stuck-key release in the kill switch.
RELEASE_ON_STOP = [0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C, 0x10, 0x11, 0x12]


def modifier_vk(name: str) -> int | None:
    """'cmd' means Ctrl on Windows (the shortcut modifier); 'fn' has no VK."""
    return _MODS.get(name)


def vk_for(name: str) -> int | None:
    return _MODS.get(name) if name in _MODS else VK.get(name)


def to_absolute(x: float, y: float, vs: Rect) -> tuple[int, int]:
    """Virtual-desktop pixel -> 0..65535 absolute coordinates for MOUSEEVENTF_VIRTUALDESK."""
    nx = round((x - vs.x) * 65535 / max(vs.w - 1, 1))
    ny = round((y - vs.y) * 65535 / max(vs.h - 1, 1))
    return min(max(nx, 0), 65535), min(max(ny, 0), 65535)
