"""Human-like mouse and keyboard control through Quartz CGEvent.

All coordinates are macOS *global display coordinates in points* (origin at the
top-left of the main display, y grows downward), which is what CGEvent uses.
Conversion from screenshot / model coordinates lives in ``perception.py``.

Design:
- ``plan_path`` is pure math (cubic Bezier + ease-in-out + optional overshoot)
  so it can be unit-tested without touching the real cursor.
- ``Hands`` turns plans into events through a backend. ``QuartzBackend`` posts
  real CGEvents; tests use a fake backend.
- Every event we post is tagged with ``JARVIS_EVENT_TAG`` in the
  ``kCGEventSourceUserData`` field, so the human-override detector (milestone 4)
  and the Rust kill switch can tell Jarvis's events apart from the user's.
- ``Hands`` tracks held keys / buttons and ``release_all()`` lifts them, so a
  cancelled action never leaves anything stuck.
"""

from __future__ import annotations

import math
import random
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Protocol, Sequence

from .geometry import Rect, clamp_to_displays

JARVIS_EVENT_TAG = 0x4A41_5256  # "JARV"

Point = tuple[float, float]

# --------------------------------------------------------------------------- #
# Motion planning (pure)
# --------------------------------------------------------------------------- #

SPEED_FACTORS = {"slow": 0.7, "normal": 1.0, "fast": 1.5}
SAMPLE_HZ = 120
OVERSHOOT_MIN_DISTANCE = 500.0  # points


@dataclass(frozen=True)
class PathPoint:
    x: float
    y: float
    t: float  # seconds since start of the move


def ease_in_out(t: float) -> float:
    """Cubic ease-in-out on [0, 1]."""
    if t < 0.5:
        return 4 * t * t * t
    return 1 - (-2 * t + 2) ** 3 / 2


def cubic_bezier(p0: Point, p1: Point, p2: Point, p3: Point, t: float) -> Point:
    u = 1 - t
    a, b, c, d = u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t
    return (
        a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0],
        a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1],
    )


def move_duration(distance: float, speed: str = "normal") -> float:
    """200 ms for tiny moves up to 700 ms for screen-wide moves (normal speed)."""
    frac = min(distance, 1600.0) / 1600.0
    base = 0.2 + 0.5 * frac**0.6
    return base / SPEED_FACTORS.get(speed, 1.0)


def _segment(
    start: Point,
    end: Point,
    duration: float,
    t0: float,
    rng: random.Random,
    curvature: float,
) -> list[PathPoint]:
    dx, dy = end[0] - start[0], end[1] - start[1]
    dist = math.hypot(dx, dy)
    if dist < 1e-6:
        return [PathPoint(end[0], end[1], t0 + duration)]
    # Unit perpendicular for bending the path sideways.
    px, py = -dy / dist, dx / dist
    off1 = curvature * dist * rng.uniform(0.7, 1.3)
    off2 = curvature * dist * rng.uniform(0.7, 1.3)
    c1 = (start[0] + dx * 0.3 + px * off1, start[1] + dy * 0.3 + py * off1)
    c2 = (start[0] + dx * 0.7 + px * off2, start[1] + dy * 0.7 + py * off2)
    n = max(int(duration * SAMPLE_HZ), 8)
    pts = []
    for i in range(1, n + 1):
        s = i / n
        x, y = cubic_bezier(start, c1, c2, end, ease_in_out(s))
        pts.append(PathPoint(x, y, t0 + s * duration))
    # Land exactly on target.
    pts[-1] = PathPoint(end[0], end[1], t0 + duration)
    return pts


def plan_path(
    start: Point,
    end: Point,
    *,
    speed: str = "normal",
    rng: random.Random | None = None,
) -> list[PathPoint]:
    """Plan a human-looking cursor path from ``start`` to ``end``.

    Returns timestamped points, *excluding* the start point and always ending
    exactly at ``end``. Long moves overshoot slightly and then correct.
    """
    rng = rng or random.Random()
    dist = math.hypot(end[0] - start[0], end[1] - start[1])
    if dist < 1.0:
        return [PathPoint(end[0], end[1], 0.0)]

    duration = move_duration(dist, speed)
    curvature = rng.uniform(0.04, 0.16) * rng.choice((-1, 1))

    if dist < OVERSHOOT_MIN_DISTANCE:
        return _segment(start, end, duration, 0.0, rng, curvature)

    ux, uy = (end[0] - start[0]) / dist, (end[1] - start[1]) / dist
    over = min(max(dist * rng.uniform(0.015, 0.035), 6.0), 25.0)
    side = rng.uniform(-4.0, 4.0)
    overshoot = (end[0] + ux * over - uy * side, end[1] + uy * over + ux * side)
    main_t = duration * 0.85
    fix_t = max(duration - main_t, 0.06)
    first = _segment(start, overshoot, main_t, 0.0, rng, curvature)
    second = _segment(overshoot, end, fix_t, main_t, rng, rng.uniform(-0.1, 0.1))
    return first + second


# --------------------------------------------------------------------------- #
# Keyboard tables
# --------------------------------------------------------------------------- #

# ANSI virtual key codes (HIToolbox/Events.h).
KEYCODES: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8,
    "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33,
    "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42,
    ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51,
    "backspace": 51, "escape": 53, "esc": 53, "forwarddelete": 117,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98,
    "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}

# modifier name -> (keycode, CGEventFlags mask)
MODIFIERS: dict[str, tuple[int, int]] = {
    "cmd": (55, 0x100000), "command": (55, 0x100000),
    "shift": (56, 0x020000),
    "alt": (58, 0x080000), "option": (58, 0x080000), "opt": (58, 0x080000),
    "ctrl": (59, 0x040000), "control": (59, 0x040000),
    "fn": (63, 0x800000),
}


def parse_combo(combo: str) -> tuple[list[str], str]:
    """'cmd+shift+t' -> (['cmd', 'shift'], 't')."""
    parts = [p.strip().lower() for p in combo.replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise ValueError("empty key combo")
    *mods, key = parts
    for m in mods:
        if m not in MODIFIERS:
            raise ValueError(f"unknown modifier {m!r} in {combo!r}")
    if key not in KEYCODES and key not in MODIFIERS:
        raise ValueError(f"unknown key {key!r} in {combo!r}")
    return mods, key


# --------------------------------------------------------------------------- #
# Backends
# --------------------------------------------------------------------------- #

MouseKind = str  # "move" | "down" | "up" | "drag"


class Backend(Protocol):
    def cursor_position(self) -> Point: ...
    def display_rects(self) -> list[Rect]: ...
    def mouse(self, kind: MouseKind, x: float, y: float, button: str, clicks: int) -> None: ...
    def key(self, keycode: int, down: bool, flags: int) -> None: ...
    def unicode_char(self, ch: str, down: bool) -> None: ...
    def scroll(self, dx: int, dy: int) -> None: ...


class QuartzBackend:
    """Posts real CGEvents. Requires Accessibility permission."""

    def __init__(self) -> None:
        import Quartz  # imported lazily so pure helpers work without pyobjc

        self.Q = Quartz
        self.source = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)

    def _post(self, ev) -> None:
        Q = self.Q
        Q.CGEventSetIntegerValueField(ev, Q.kCGEventSourceUserData, JARVIS_EVENT_TAG)
        Q.CGEventPost(Q.kCGHIDEventTap, ev)

    def cursor_position(self) -> Point:
        loc = self.Q.CGEventGetLocation(self.Q.CGEventCreate(None))
        return (float(loc.x), float(loc.y))

    def display_rects(self) -> list[Rect]:
        """Every active display in global points (secondary ones may be negative)."""
        Q = self.Q
        _, ids, count = Q.CGGetActiveDisplayList(32, None, None)
        rects = [Q.CGDisplayBounds(d) for d in ids[:count]] or [Q.CGDisplayBounds(Q.CGMainDisplayID())]
        return [Rect(r.origin.x, r.origin.y, r.size.width, r.size.height) for r in rects]

    def mouse(self, kind: MouseKind, x: float, y: float, button: str, clicks: int) -> None:
        Q = self.Q
        table = {
            "left": (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp, Q.kCGEventLeftMouseDragged, Q.kCGMouseButtonLeft),
            "right": (Q.kCGEventRightMouseDown, Q.kCGEventRightMouseUp, Q.kCGEventRightMouseDragged, Q.kCGMouseButtonRight),
            "middle": (Q.kCGEventOtherMouseDown, Q.kCGEventOtherMouseUp, Q.kCGEventOtherMouseDragged, Q.kCGMouseButtonCenter),
        }
        down, up, drag, btn = table.get(button, table["left"])
        types = {"move": Q.kCGEventMouseMoved, "down": down, "up": up, "drag": drag}
        ev = Q.CGEventCreateMouseEvent(self.source, types[kind], (x, y), btn)
        if kind in ("down", "up"):
            Q.CGEventSetIntegerValueField(ev, Q.kCGMouseEventClickState, clicks)
        self._post(ev)

    def key(self, keycode: int, down: bool, flags: int) -> None:
        Q = self.Q
        ev = Q.CGEventCreateKeyboardEvent(self.source, keycode, down)
        Q.CGEventSetFlags(ev, flags)
        self._post(ev)

    def unicode_char(self, ch: str, down: bool) -> None:
        Q = self.Q
        ev = Q.CGEventCreateKeyboardEvent(self.source, 0, down)
        Q.CGEventSetFlags(ev, 0)
        Q.CGEventKeyboardSetUnicodeString(ev, len(ch.encode("utf-16-le")) // 2, ch)
        self._post(ev)

    def scroll(self, dx: int, dy: int) -> None:
        Q = self.Q
        ev = Q.CGEventCreateScrollWheelEvent(self.source, Q.kCGScrollEventUnitPixel, 2, dy, dx)
        self._post(ev)


def accessibility_trusted(prompt: bool = False) -> bool:
    """True if this process (or its responsible app) has Accessibility access."""
    import ApplicationServices as AS

    if prompt:
        opts = {AS.kAXTrustedCheckOptionPrompt: True}
        return bool(AS.AXIsProcessTrustedWithOptions(opts))
    return bool(AS.AXIsProcessTrusted())


# --------------------------------------------------------------------------- #
# Hands
# --------------------------------------------------------------------------- #


class Cancelled(Exception):
    """Raised when an action is interrupted through ``Hands.cancel``."""


class Hands:
    def __init__(
        self,
        backend: Backend | None = None,
        *,
        speed: str = "normal",
        rng: random.Random | None = None,
        sleep: Callable[[float], None] = time.sleep,
        on_planned_path: Callable[[list[Point]], None] | None = None,
    ) -> None:
        self.backend = backend or QuartzBackend()
        self.speed = speed
        self.rng = rng or random.Random()
        self.sleep = sleep
        self.on_planned_path = on_planned_path
        self.cancel = threading.Event()
        self._held_buttons: set[str] = set()
        self._held_keys: dict[int, int] = {}  # keycode -> flags it was pressed with
        self._rects: list[Rect] | None = None

    # ---- helpers -------------------------------------------------------- #

    def _check(self) -> None:
        if self.cancel.is_set():
            self.release_all()
            raise Cancelled()

    def _pause(self, seconds: float) -> None:
        # Sleep in small slices so cancellation is responsive.
        end = time.monotonic() + seconds if self.sleep is time.sleep else None
        if end is None:
            self.sleep(seconds)
            self._check()
            return
        while True:
            self._check()
            left = end - time.monotonic()
            if left <= 0:
                return
            self.sleep(min(left, 0.02))

    def _clamp(self, p: Point) -> Point:
        """Keep targets on a real display; points in gaps between monitors snap to the nearest."""
        if self._rects is None:
            self._rects = self.backend.display_rects()
        return clamp_to_displays(self._rects, p[0], p[1])

    def refresh_displays(self) -> None:
        """Call after monitors are plugged in / rearranged."""
        self._rects = None

    def _jitter(self, base: float, spread: float = 0.35) -> float:
        return max(0.0, base * self.rng.uniform(1 - spread, 1 + spread))

    # ---- mouse ---------------------------------------------------------- #

    def position(self) -> Point:
        return self.backend.cursor_position()

    def move_to(self, x: float, y: float) -> None:
        target = self._clamp((x, y))
        start = self.backend.cursor_position()
        path = plan_path(start, target, speed=self.speed, rng=self.rng)
        if self.on_planned_path:
            self.on_planned_path([start] + [(p.x, p.y) for p in path])
        held = next(iter(self._held_buttons), None)
        kind = "drag" if held else "move"
        t_prev = 0.0
        for p in path:
            self._pause(p.t - t_prev)
            t_prev = p.t
            px, py = self._clamp((p.x, p.y))
            self.backend.mouse(kind, px, py, held or "left", 0)

    def mouse_down(self, button: str = "left", clicks: int = 1) -> None:
        self._check()
        x, y = self.backend.cursor_position()
        self._held_buttons.add(button)
        self.backend.mouse("down", x, y, button, clicks)

    def mouse_up(self, button: str = "left", clicks: int = 1) -> None:
        x, y = self.backend.cursor_position()
        self.backend.mouse("up", x, y, button, clicks)
        self._held_buttons.discard(button)

    def click(self, x: float | None = None, y: float | None = None, *, button: str = "left", count: int = 1) -> None:
        if x is not None and y is not None:
            self.move_to(x, y)
            self._pause(self._jitter(0.08))
        for n in range(1, count + 1):
            self.mouse_down(button, n)
            self._pause(self._jitter(0.06, 0.4))
            self.mouse_up(button, n)
            if n < count:
                self._pause(self._jitter(0.09, 0.3))

    def double_click(self, x: float | None = None, y: float | None = None) -> None:
        self.click(x, y, count=2)

    def right_click(self, x: float | None = None, y: float | None = None) -> None:
        self.click(x, y, button="right")

    def drag(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self.move_to(x1, y1)
        self._pause(self._jitter(0.1))
        self.mouse_down("left")
        try:
            self._pause(self._jitter(0.12))
            self.move_to(x2, y2)
            self._pause(self._jitter(0.1))
        finally:
            if "left" in self._held_buttons:
                self.mouse_up("left")

    def scroll(self, dx: int = 0, dy: int = 0, *, steps: int | None = None) -> None:
        """Scroll by pixels (positive dy = content moves down / scroll up)."""
        steps = steps or max(1, min(20, int(max(abs(dx), abs(dy)) / 40) or 1))
        for i in range(steps):
            sx = round(dx * (i + 1) / steps) - round(dx * i / steps)
            sy = round(dy * (i + 1) / steps) - round(dy * i / steps)
            self.backend.scroll(sx, sy)
            self._pause(self._jitter(0.016, 0.3))

    # ---- keyboard ------------------------------------------------------- #

    def _key(self, keycode: int, down: bool, flags: int) -> None:
        if down:
            self._held_keys[keycode] = flags
        else:
            self._held_keys.pop(keycode, None)
        self.backend.key(keycode, down, flags)

    def key_combo(self, combo: str) -> None:
        mods, key = parse_combo(combo)
        flags = 0
        pressed: list[tuple[int, int]] = []
        try:
            for m in mods:
                code, mask = MODIFIERS[m]
                flags |= mask
                self._key(code, True, flags)
                pressed.append((code, mask))
                self._pause(self._jitter(0.03))
            code = KEYCODES[key] if key in KEYCODES else MODIFIERS[key][0]
            self._key(code, True, flags)
            self._pause(self._jitter(0.05))
            self._key(code, False, flags)
        finally:
            for code, mask in reversed(pressed):
                flags &= ~mask
                self._key(code, False, flags)

    def _current_flags(self) -> int:
        flags = 0
        for name, (code, mask) in MODIFIERS.items():
            if code in self._held_keys:
                flags |= mask
        return flags

    def key_down(self, key: str) -> None:
        """Hold a key (e.g. 'shift'). Held keys are released by release_all()."""
        self._check()
        k = key.lower()
        if k in MODIFIERS:
            code, mask = MODIFIERS[k]
            self._key(code, True, self._current_flags() | mask)
        else:
            self._key(KEYCODES[k], True, self._current_flags())

    def key_up(self, key: str) -> None:
        k = key.lower()
        if k in MODIFIERS:
            code, mask = MODIFIERS[k]
            self._key(code, False, self._current_flags() & ~mask)
        else:
            self._key(KEYCODES[k], False, self._current_flags())

    def press(self, key: str) -> None:
        self.key_combo(key)

    def type_text(self, text: str, *, cps: float = 12.0) -> None:
        """Type text one character at a time with human-ish jitter."""
        cps *= SPEED_FACTORS.get(self.speed, 1.0)
        base = 1.0 / cps
        for ch in text:
            self._check()
            if ch == "\n":
                self._key(KEYCODES["return"], True, 0)
                self._key(KEYCODES["return"], False, 0)
            elif ch == "\t":
                self._key(KEYCODES["tab"], True, 0)
                self._key(KEYCODES["tab"], False, 0)
            else:
                self.backend.unicode_char(ch, True)
                self.backend.unicode_char(ch, False)
            delay = self._jitter(base, 0.45)
            if ch in " .,;:!?\n":
                delay += self._jitter(base * 0.6)
            self._pause(delay)

    # ---- safety --------------------------------------------------------- #

    def release_all(self) -> None:
        """Lift every key and mouse button we pressed. Never raises."""
        for code in list(self._held_keys):
            try:
                self.backend.key(code, False, 0)
            except Exception:
                pass
        self._held_keys.clear()
        if self._held_buttons:
            try:
                x, y = self.backend.cursor_position()
            except Exception:
                x, y = 0.0, 0.0
            for b in list(self._held_buttons):
                try:
                    self.backend.mouse("up", x, y, b, 1)
                except Exception:
                    pass
        self._held_buttons.clear()


def path_points(path: Iterable[PathPoint]) -> Sequence[Point]:
    return [(p.x, p.y) for p in path]
