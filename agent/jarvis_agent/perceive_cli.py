"""`jarvis-perceive` — inspect what Jarvis sees.

    uv run jarvis-perceive permissions [--request] [--open]
    uv run jarvis-perceive displays
    uv run jarvis-perceive screenshot [--display N | --all-displays] [--max-side PX] [-o out.png]
    uv run jarvis-perceive ax [--app BUNDLE_OR_NAME] [--delay S] [--actionable] [--json]
    uv run jarvis-perceive overlay [--app ...] [--delay S] [--display N | --all-displays]
                                   [--max-side PX] [--containers] [--open] [-o out.png]

`overlay` takes a screenshot, draws every accessibility frame of the target
app (plus display borders and the cursor) and saves a PNG + JSON, so you can
check the coordinate mapping is exact.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime

from . import accessibility as ax
from . import perception as P

from .config import LOG_DIR

DEBUG_DIR = str(LOG_DIR / "debug")


def _open(path: str) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    else:
        subprocess.run(["open", path])


def _status(ok: bool) -> str:
    return "\033[32mgranted\033[0m" if ok else "\033[31mMISSING\033[0m"


def cmd_permissions(a) -> int:
    sr = P.screen_recording_granted(request=a.request)
    acc = P.accessibility_granted(request=a.request)
    print(f"Screen Recording : {_status(sr)}")
    print(f"Accessibility    : {_status(acc)}")
    if not sr:
        print("\n" + P.SCREEN_RECORDING_HELP)
        if a.open:
            P.open_settings_pane("screen_recording")
    if not acc:
        print("\n" + P.ACCESSIBILITY_HELP)
        if a.open:
            P.open_settings_pane("accessibility")
    return 0 if sr and acc else 1


def cmd_displays(a) -> int:
    cur = P.cursor_position()
    for d in P.list_displays():
        b = d.bounds
        here = "  <- cursor" if d.bounds.contains(*cur) else ""
        print(
            f"[{d.index}] {d.name or 'display'} id={d.id}{' (main)' if d.is_main else ''}\n"
            f"     points: origin=({b.x:g}, {b.y:g}) size={b.w:g}x{b.h:g}\n"
            f"     pixels: {d.pixel_w}x{d.pixel_h}  scale={d.scale_x:g}x{d.scale_y:g}{here}"
        )
    print(f"cursor: ({cur[0]:.1f}, {cur[1]:.1f}) global points")
    return 0


def _shot(a):
    max_side = None if a.max_side == 0 else a.max_side
    return P.capture(a.display, all_displays=a.all_displays, max_long_side=max_side)


def _out_path(a, stem: str) -> str:
    if a.output:
        return a.output
    os.makedirs(DEBUG_DIR, exist_ok=True)
    return os.path.join(DEBUG_DIR, f"{stem}-{datetime.now():%Y%m%d-%H%M%S}.png")


def _describe(shot) -> str:
    r = shot.frame.region
    return (
        f"region=({r.x:g},{r.y:g} {r.w:g}x{r.h:g}pt)  native={shot.native_size[0]}x{shot.native_size[1]}px  "
        f"image={shot.image.width}x{shot.image.height}px  "
        f"image px/pt={shot.frame.sx:.4g}  via={shot.method}"
    )


def cmd_screenshot(a) -> int:
    shot = _shot(a)
    path = shot.save(_out_path(a, "screenshot"))
    print(_describe(shot))
    print(path)
    if not shot.permission_ok:
        print("\n" + P.SCREEN_RECORDING_HELP, file=sys.stderr)
    if a.open:
        _open(path)
    return 0 if shot.permission_ok else 1


def _target_app(a) -> ax.AppInfo:
    if a.delay:
        print(f"switch to the target app — reading in {a.delay:g}s…", file=sys.stderr)
        time.sleep(a.delay)
    return ax.find_app(a.app) if a.app else ax.frontmost_app()


def cmd_ax(a) -> int:
    tree = ax.app_tree(_target_app(a), max_depth=a.depth, include_menubar=a.menubar)
    if a.json:
        print(json.dumps(tree.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(tree.outline(actionable_only=a.actionable))
    return 0


def _window_elements(pid: int | None) -> list[ax.UIElement]:
    """Window-server frames as pseudo AX elements (works without Accessibility)."""
    return [
        ax.UIElement(id=i, role="AXWindow", title=f"{w.owner}: {w.title}".rstrip(": "), frame=w.bounds)
        for i, w in enumerate(P.window_list(pid), 1)
    ]


def cmd_overlay(a) -> int:
    app = _target_app(a)
    warnings = []
    elements: list[ax.UIElement]
    try:
        tree = ax.app_tree(app, max_depth=a.depth, include_menubar=a.menubar)
        elements = list(tree.elements())
        tree_dict = tree.to_dict()
    except ax.AccessibilityError:
        warnings.append("ACCESSIBILITY PERMISSION MISSING - showing window-server frames of all apps only")
        print(P.ACCESSIBILITY_HELP + "\nFalling back to window frames from the window server.\n", file=sys.stderr)
        tree_dict = {"app": app.name, "windows": []}
        elements = []
        a.windows = True
    if a.windows:
        elements += _window_elements(None if not tree_dict["windows"] else app.pid)
    shot = _shot(a)
    from .debug_overlay import draw_overlay

    if not shot.permission_ok:
        warnings.append("SCREEN RECORDING PERMISSION MISSING - app windows are not captured; boxes float over wallpaper")
    header = f"{app.name} ({app.bundle_id})  {len(elements)} elements\n{_describe(shot)}"
    img = draw_overlay(
        shot.image,
        shot.frame,
        elements,
        displays=shot.displays,
        cursor=P.cursor_position(),
        header=header,
        warning="\n".join(warnings),
        show_containers=a.containers,
    )
    path = _out_path(a, "overlay")
    img.save(path)
    with open(os.path.splitext(path)[0] + ".json", "w") as f:
        json.dump({"capture": _describe(shot), **tree_dict}, f, indent=1, ensure_ascii=False)
    print(header)
    print(path)
    if not shot.permission_ok:
        print("\n" + P.SCREEN_RECORDING_HELP, file=sys.stderr)
    if a.open:
        _open(path)
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(prog="jarvis-perceive", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("permissions", help="check Screen Recording + Accessibility")
    p.add_argument("--request", action="store_true", help="show the macOS permission prompts")
    p.add_argument("--open", action="store_true", help="open the right System Settings pane")
    p.set_defaults(fn=cmd_permissions)

    sub.add_parser("displays", help="list displays and coordinates").set_defaults(fn=cmd_displays)

    def capture_args(p):
        g = p.add_mutually_exclusive_group()
        g.add_argument("--display", type=int, help="display index from `displays` (default: active)")
        g.add_argument("--all-displays", action="store_true", help="capture the whole desktop")
        p.add_argument("--max-side", type=int, default=0,
                       help="downscale long side to PX (default 0 = native resolution)")
        p.add_argument("-o", "--output")
        p.add_argument("--open", action="store_true", help="open the PNG in Preview")

    def app_args(p):
        p.add_argument("--app", help="bundle id or app name (default: frontmost app)")
        p.add_argument("--delay", type=float, default=0, help="seconds to wait so you can switch apps")
        p.add_argument("--depth", type=int, default=30)
        p.add_argument("--menubar", action="store_true", help="include the app's menu bar")

    p = sub.add_parser("screenshot", help="save a screenshot")
    capture_args(p)
    p.set_defaults(fn=cmd_screenshot)

    p = sub.add_parser("ax", help="dump the accessibility tree")
    app_args(p)
    p.add_argument("--actionable", action="store_true", help="flat list of actionable elements")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_ax)

    p = sub.add_parser("overlay", help="screenshot + AX frames drawn on top")
    app_args(p)
    capture_args(p)
    p.add_argument("--containers", action="store_true", help="also draw groups/containers")
    p.add_argument("--windows", action="store_true",
                   help="also draw window-server frames (used automatically without Accessibility)")
    p.set_defaults(fn=cmd_overlay)

    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except ax.AccessibilityError as e:
        print(f"{e}\n\n{P.ACCESSIBILITY_HELP}", file=sys.stderr)
        return 2
    except LookupError as e:
        print(e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
