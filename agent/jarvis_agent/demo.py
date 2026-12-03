"""Milestone 1 demo: glide the cursor through 5 points, open TextEdit, type a sentence.

    uv run jarvis-demo            # real run (needs Accessibility for your terminal)
    uv run jarvis-demo --dry-run  # only print the planned paths

Ctrl-C at any time stops it and releases any held key/button.
"""

from __future__ import annotations

import argparse
import math
import signal
import subprocess
import sys
import time

from .actions import Hands, accessibility_trusted, default_backend, plan_path

SENTENCE = "Hello from Jarvis. This sentence was typed one key at a time."


def demo_points(bounds: tuple[float, float, float, float]) -> list[tuple[float, float]]:
    """Five points spread over the main area: corners-ish then centre."""
    x0, y0, x1, y1 = bounds
    w, h = x1 - x0, y1 - y0
    rel = [(0.2, 0.2), (0.8, 0.25), (0.75, 0.8), (0.25, 0.75), (0.5, 0.5)]
    return [(x0 + w * rx, y0 + h * ry) for rx, ry in rel]


def main_display_bounds() -> tuple[float, float, float, float]:
    import Quartz

    r = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    return (r.origin.x, r.origin.y, r.origin.x + r.size.width, r.origin.y + r.size.height)


def open_textedit_document() -> None:
    script = (
        'tell application "TextEdit"\n'
        "  activate\n"
        "  make new document\n"
        "end tell"
    )
    subprocess.run(["osascript", "-e", script], check=True, capture_output=True)
    time.sleep(1.0)


def textedit_window_center() -> tuple[float, float] | None:
    script = (
        'tell application "System Events" to tell process "TextEdit"\n'
        "  set {x, y} to position of front window\n"
        "  set {w, h} to size of front window\n"
        "end tell\n"
        'return (x + w / 2) & "," & (y + h / 2)'
    )
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    try:
        x, y = (float(v) for v in r.stdout.replace(" ", "").strip().split(",") if v)
        return x, y
    except ValueError:
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="print planned paths, do not move")
    ap.add_argument("--speed", choices=["slow", "normal", "fast"], default="normal")
    ap.add_argument("--no-textedit", action="store_true", help="only do the cursor tour")
    args = ap.parse_args(argv)

    bounds = main_display_bounds()
    points = demo_points(bounds)

    if args.dry_run:
        pos = default_backend().cursor_position()
        for target in points:
            path = plan_path(pos, target, speed=args.speed)
            dist = math.hypot(target[0] - pos[0], target[1] - pos[1])
            print(
                f"{pos[0]:7.1f},{pos[1]:7.1f} -> {target[0]:7.1f},{target[1]:7.1f}  "
                f"dist={dist:6.0f}pt  samples={len(path):3d}  duration={path[-1].t * 1000:4.0f}ms"
            )
            pos = target
        return 0

    if not accessibility_trusted(prompt=True):
        print(
            "Accessibility permission is missing for the app running this script\n"
            "(Terminal / iTerm / your IDE). Grant it in System Settings > Privacy &\n"
            "Security > Accessibility, then run again.",
            file=sys.stderr,
        )
        return 2

    hands = Hands(speed=args.speed)
    signal.signal(signal.SIGINT, lambda *_: hands.cancel.set())

    print("Starting in 3 s — hands off the mouse. Ctrl-C to stop.")
    time.sleep(3)
    try:
        for i, (x, y) in enumerate(points, 1):
            print(f"  move {i}/5 -> ({x:.0f}, {y:.0f})")
            hands.move_to(x, y)
            time.sleep(0.35)
        if not args.no_textedit:
            print("  opening TextEdit")
            open_textedit_document()
            center = textedit_window_center()
            if center:
                hands.click(*center)  # focus the text area like a human would
                time.sleep(0.3)
            print("  typing")
            hands.type_text(SENTENCE)
    except Exception as e:  # includes Cancelled
        hands.release_all()
        print(f"stopped: {type(e).__name__} {e}".rstrip())
        return 130
    finally:
        hands.release_all()
    print("done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
