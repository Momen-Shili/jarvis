import math
import random

import pytest

from jarvis_agent.geometry import Rect
from jarvis_agent.actions import (
    Cancelled,
    Hands,
    OVERSHOOT_MIN_DISTANCE,
    ease_in_out,
    move_duration,
    parse_combo,
    plan_path,
)


class FakeBackend:
    def __init__(self, pos=(100.0, 100.0), rects=None):
        self.pos = pos
        self.rects = rects or [Rect(0, 0, 1920, 1080)]
        self.events = []

    def cursor_position(self):
        return self.pos

    def display_rects(self):
        return self.rects

    def mouse(self, kind, x, y, button, clicks):
        if kind in ("move", "drag"):
            self.pos = (x, y)
        self.events.append(("mouse", kind, round(x), round(y), button, clicks))

    def key(self, name, down, mods):
        self.events.append(("key", name, down, frozenset(mods)))

    def unicode_char(self, ch, down):
        self.events.append(("char", ch, down))

    def scroll(self, dx, dy):
        self.events.append(("scroll", dx, dy))


def make_hands(**kw):
    be = FakeBackend(**kw)
    return Hands(be, rng=random.Random(1), sleep=lambda s: None), be


# ---- path planning -------------------------------------------------------- #


def test_ease_endpoints_and_monotonic():
    assert ease_in_out(0) == 0 and ease_in_out(1) == 1
    vals = [ease_in_out(i / 100) for i in range(101)]
    assert all(b >= a for a, b in zip(vals, vals[1:]))


@pytest.mark.parametrize("dist", [5, 50, 300, 800, 2500])
def test_duration_in_range(dist):
    assert 0.2 <= move_duration(dist) <= 0.7


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("end", [(130, 90), (700, 400), (1800, 1000), (10, 1050)])
def test_path_lands_exactly_and_never_teleports(seed, end):
    start = (100.0, 100.0)
    path = plan_path(start, end, rng=random.Random(seed))
    assert (path[-1].x, path[-1].y) == end
    times = [p.t for p in path]
    assert all(b > a for a, b in zip(times, times[1:]))
    assert 0.2 <= times[-1] <= 0.7 + 1e-9
    dist = math.hypot(end[0] - start[0], end[1] - start[1])
    prev = start
    for p in path:
        step = math.hypot(p.x - prev[0], p.y - prev[1])
        # never jump more than ~1/15 of the distance (+ slack for curvature)
        assert step <= dist / 15 + 25, step
        prev = (p.x, p.y)
    assert len(path) >= 8


def test_long_moves_overshoot_short_moves_do_not():
    start = (0.0, 500.0)
    far = (1500.0, 500.0)
    path = plan_path(start, far, rng=random.Random(3))
    assert max(p.x for p in path) > far[0] + 3

    near = (OVERSHOOT_MIN_DISTANCE - 100, 500.0)
    for seed in range(10):
        p2 = plan_path(start, near, rng=random.Random(seed))
        assert max(p.x for p in p2) <= near[0] + 1e-6


def test_path_is_curved_not_straight():
    start, end = (0.0, 0.0), (1000.0, 0.0)
    path = plan_path(start, end, rng=random.Random(7))
    assert max(abs(p.y) for p in path) > 10


def test_zero_distance():
    path = plan_path((5, 5), (5, 5))
    assert len(path) == 1 and (path[0].x, path[0].y) == (5, 5)


# ---- Hands ---------------------------------------------------------------- #


def test_move_emits_planned_path_and_reaches_target():
    seen = []
    hands, be = make_hands()
    hands.on_planned_path = seen.append
    hands.move_to(900, 600)
    assert be.pos == (900, 600)
    assert seen and seen[0][0] == (100.0, 100.0) and seen[0][-1] == (900, 600)
    assert all(e[1] == "move" for e in be.events)


def test_move_clamped_to_screen():
    hands, be = make_hands()
    hands.move_to(-500, 99999)
    assert be.pos == (0, 1079)


def test_double_click_click_states():
    hands, be = make_hands()
    hands.double_click()
    clicks = [(e[1], e[5]) for e in be.events if e[0] == "mouse"]
    assert clicks == [("down", 1), ("up", 1), ("down", 2), ("up", 2)]


def test_right_click_uses_right_button():
    hands, be = make_hands()
    hands.right_click()
    assert {e[4] for e in be.events} == {"right"}


def test_drag_uses_drag_events_and_releases():
    hands, be = make_hands()
    hands.drag(200, 200, 600, 400)
    kinds = [e[1] for e in be.events]
    down = kinds.index("down")
    up = kinds.index("up")
    assert all(k == "drag" for k in kinds[down + 1 : up])
    assert be.pos == (600, 400)
    assert not hands._held_buttons


def test_cancel_mid_drag_releases_button():
    hands, be = make_hands()
    calls = {"n": 0}

    def sleep(_):
        # cancel ~20 samples into the drag, while the button is held
        if hands._held_buttons:
            calls["n"] += 1
            if calls["n"] == 20:
                hands.cancel.set()

    hands.sleep = sleep
    with pytest.raises(Cancelled):
        hands.drag(200, 200, 1500, 900)
    assert be.events[-1][:2] == ("mouse", "up")
    assert not hands._held_buttons


def test_key_combo_order_and_flags():
    hands, be = make_hands()
    hands.key_combo("cmd+shift+t")
    keys = [(e[1], e[2], e[3]) for e in be.events]
    F = frozenset
    assert keys == [
        ("cmd", True, F({"cmd"})),
        ("shift", True, F({"cmd", "shift"})),
        ("t", True, F({"cmd", "shift"})),
        ("t", False, F({"cmd", "shift"})),
        ("shift", False, F({"cmd"})),
        ("cmd", False, F()),
    ]
    assert not hands._held_keys


def test_mac_key_mapping():
    from jarvis_agent.actions import MAC_KEYCODES, MAC_MODIFIERS, KEY_NAMES, mac_flags

    assert KEY_NAMES <= set(MAC_KEYCODES)
    assert MAC_KEYCODES["t"] == 17 and MAC_MODIFIERS["cmd"][0] == 55
    assert mac_flags(frozenset({"cmd", "shift"})) == 0x100000 | 0x020000


def test_windows_key_mapping():
    from jarvis_agent.actions import KEY_NAMES, MODIFIER_NAMES
    from jarvis_agent.platform.win_keys import VK, modifier_vk

    assert KEY_NAMES <= set(VK)
    assert modifier_vk("cmd") == 0xA2  # Ctrl is the shortcut key on Windows
    assert modifier_vk("win") == 0x5B
    assert {modifier_vk(m) for m in MODIFIER_NAMES - {"fn"}} == {0xA2, 0xA4, 0xA0, 0x5B}


def test_release_all_lifts_held_keys_and_buttons():
    hands, be = make_hands()
    hands.key_down("shift")
    hands.key_down("a")
    hands.mouse_down("left")
    be.events.clear()
    hands.release_all()
    assert be.events[0] == ("key", "a", False, frozenset())
    assert be.events[1] == ("key", "shift", False, frozenset())
    assert be.events[2][:2] == ("mouse", "up")
    assert not hands._held_keys and not hands._held_buttons


def test_interrupt_raises_and_releases():
    from jarvis_agent.actions import Interrupted

    hands, be = make_hands()
    hands.key_down("shift")
    hands.interrupt.set()
    with pytest.raises(Interrupted):
        hands.move_to(500, 500)
    assert ("key", "shift", False, frozenset()) in be.events


def test_parse_combo_errors():
    assert parse_combo("Cmd + Space") == (["cmd"], "space")
    with pytest.raises(ValueError):
        parse_combo("hyper+x")
    with pytest.raises(ValueError):
        parse_combo("cmd+nosuchkey")


def test_type_text_unicode_and_newline():
    hands, be = make_hands()
    hands.type_text("hé\n")
    assert be.events == [
        ("char", "h", True), ("char", "h", False),
        ("char", "é", True), ("char", "é", False),
        ("key", "return", True, frozenset()), ("key", "return", False, frozenset()),
    ]


def test_scroll_total_preserved():
    hands, be = make_hands()
    hands.scroll(dy=-333)
    assert sum(e[2] for e in be.events) == -333


def test_move_onto_secondary_display_with_negative_coords():
    # secondary display to the left of and above the main one
    rects = [Rect(0, 0, 1470, 956), Rect(-1920, -300, 1920, 1080)]
    hands, be = make_hands(rects=rects)
    hands.move_to(-1500, -200)
    assert be.pos == (-1500, -200)
    # every intermediate sample stays on some display
    assert all(any(r.contains(e[2], e[3]) for r in rects) for e in be.events)


def test_target_in_gap_between_displays_snaps_to_nearest():
    rects = [Rect(0, 0, 1470, 956), Rect(-1920, -300, 1920, 1080)]
    hands, be = make_hands(rects=rects)
    hands.move_to(-100, 900)  # below the left monitor, left of the main one
    assert be.pos == (0, 900)
