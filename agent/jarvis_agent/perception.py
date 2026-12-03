"""Screen perception: displays, permissions, screenshots (multi-monitor, Retina-correct).

Windows: displays, windows and capture come from ``platform/windows.py`` (mss);
there are no permissions to grant. The rest of this docstring is about macOS.

Capture uses ``CGWindowListCreateImage`` (deprecated since macOS 14 but still
working on macOS 26, ~90 ms for a Retina display) and falls back to the
``screencapture`` CLI. ScreenCaptureKit can replace both later without changing
the ``Screenshot`` API.

Without the Screen Recording permission macOS still returns an image, but it
contains only the wallpaper and menu bar — no app windows. That silently breaks
the agent, so ``capture`` checks the permission and warns loudly.
"""

from __future__ import annotations

import io
import logging
import os
import subprocess
import tempfile
import time
from dataclasses import dataclass, field

from PIL import Image

from .geometry import Display, Frame, Rect, display_at, fit_size, nearest_display
from .platform import IS_WINDOWS

log = logging.getLogger("jarvis.perception")

DEFAULT_MAX_LONG_SIDE = 1440

SCREEN_RECORDING_HELP = (
    "Screen Recording permission is MISSING for the app running Jarvis.\n"
    "Screenshots will show only the wallpaper and menu bar (no windows).\n"
    "Fix: System Settings > Privacy & Security > Screen & System Audio Recording,\n"
    "enable it for your terminal (dev) or Jarvis.app (release), then restart that app."
)
ACCESSIBILITY_HELP = (
    "Accessibility permission is MISSING for the app running Jarvis.\n"
    "The UI element tree and mouse/keyboard control will not work.\n"
    "Fix: System Settings > Privacy & Security > Accessibility, enable your\n"
    "terminal (dev) or Jarvis.app (release)."
)
SETTINGS_URLS = {
    "screen_recording": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
}


# --------------------------------------------------------------------------- #
# Permissions
# --------------------------------------------------------------------------- #


def screen_recording_granted(request: bool = False) -> bool:
    if IS_WINDOWS:
        return True
    import Quartz

    if Quartz.CGPreflightScreenCaptureAccess():
        return True
    if request:
        Quartz.CGRequestScreenCaptureAccess()  # shows the system prompt once
    return False


def accessibility_granted(request: bool = False) -> bool:
    if IS_WINDOWS:
        return True
    import ApplicationServices as AS

    if request:
        return bool(AS.AXIsProcessTrustedWithOptions({AS.kAXTrustedCheckOptionPrompt: True}))
    return bool(AS.AXIsProcessTrusted())


def open_settings_pane(which: str) -> None:
    if IS_WINDOWS:
        return
    subprocess.run(["open", SETTINGS_URLS[which]], check=False)


_warned_screen_recording = False


def warn_if_no_screen_recording() -> bool:
    """Log a loud warning once per process. Returns True if the permission is granted."""
    global _warned_screen_recording
    ok = screen_recording_granted()
    if not ok and not _warned_screen_recording:
        _warned_screen_recording = True
        log.warning(SCREEN_RECORDING_HELP)
    return ok


# --------------------------------------------------------------------------- #
# Displays
# --------------------------------------------------------------------------- #


def list_displays() -> list[Display]:
    """Active displays, main first. Bounds in global points (may be negative)."""
    if IS_WINDOWS:
        from .platform import windows as w32

        return w32.list_displays()
    import AppKit
    import Quartz as Q

    names: dict[int, str] = {}
    for s in AppKit.NSScreen.screens():
        did = s.deviceDescription().get("NSScreenNumber")
        if did is not None:
            names[int(did)] = str(s.localizedName())

    _, ids, count = Q.CGGetActiveDisplayList(32, None, None)
    out: list[Display] = []
    for did in ids[:count]:
        b = Q.CGDisplayBounds(did)
        mode = Q.CGDisplayCopyDisplayMode(did)
        pw = int(Q.CGDisplayModeGetPixelWidth(mode)) if mode else int(b.size.width)
        ph = int(Q.CGDisplayModeGetPixelHeight(mode)) if mode else int(b.size.height)
        out.append(
            Display(
                id=int(did),
                index=0,
                bounds=Rect(b.origin.x, b.origin.y, b.size.width, b.size.height),
                pixel_w=pw,
                pixel_h=ph,
                is_main=bool(Q.CGDisplayIsMain(did)),
                name=names.get(int(did), ""),
            )
        )
    out.sort(key=lambda d: (not d.is_main, d.bounds.x, d.bounds.y))
    return [Display(**{**d.__dict__, "index": i}) for i, d in enumerate(out)]


def cursor_position() -> tuple[float, float]:
    if IS_WINDOWS:
        from .platform import windows as w32

        return w32.cursor_position()
    import Quartz as Q

    p = Q.CGEventGetLocation(Q.CGEventCreate(None))
    return (float(p.x), float(p.y))


def active_display(displays: list[Display] | None = None) -> Display:
    """Display with the focused window if known, else the one under the cursor."""
    displays = displays or list_displays()
    try:
        from .accessibility import focused_window_frame

        fr = focused_window_frame()
        if fr is not None:
            # display containing the largest part of the window
            best = max(displays, key=lambda d: _area(d.bounds.intersection(fr)))
            if _area(best.bounds.intersection(fr)) > 0:
                return best
    except Exception:  # AX not granted etc.
        pass
    return nearest_display(displays, *cursor_position())


@dataclass(frozen=True)
class WindowInfo:
    id: int
    owner: str
    pid: int
    title: str  # empty unless Screen Recording is granted
    bounds: Rect  # global points
    layer: int


def window_list(pid: int | None = None, include_system: bool = False) -> list[WindowInfo]:
    """On-screen windows front-to-back from the window server. Needs no Accessibility."""
    if IS_WINDOWS:
        from .platform import windows as w32

        return [
            WindowInfo(id=h, owner=w32.process_name(p), pid=p, title=t, bounds=r, layer=0)
            for h, t, p, r in w32.top_windows()
            if pid is None or p == pid
        ]
    import Quartz as Q

    opts = Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements
    out = []
    for w in Q.CGWindowListCopyWindowInfo(opts, Q.kCGNullWindowID) or []:
        layer = int(w.get("kCGWindowLayer", 0))
        if layer != 0 and not include_system:
            continue
        wpid = int(w.get("kCGWindowOwnerPID", 0))
        if pid is not None and wpid != pid:
            continue
        b = w.get("kCGWindowBounds") or {}
        out.append(
            WindowInfo(
                id=int(w.get("kCGWindowNumber", 0)),
                owner=str(w.get("kCGWindowOwnerName", "")),
                pid=wpid,
                title=str(w.get("kCGWindowName", "") or ""),
                bounds=Rect(float(b.get("X", 0)), float(b.get("Y", 0)), float(b.get("Width", 0)), float(b.get("Height", 0))),
                layer=layer,
            )
        )
    return out


def _area(r: Rect | None) -> float:
    return r.w * r.h if r else 0.0


# --------------------------------------------------------------------------- #
# Capture
# --------------------------------------------------------------------------- #


@dataclass
class Screenshot:
    image: Image.Image  # possibly downscaled
    frame: Frame  # maps image pixels <-> global points
    native_size: tuple[int, int]  # physical pixels captured before downscaling
    displays: list[Display] = field(default_factory=list)  # displays overlapping region
    permission_ok: bool = True
    method: str = "cg"
    captured_at: float = field(default_factory=time.time)

    def save(self, path: str) -> str:
        self.image.save(path)
        return path

    def png_bytes(self) -> bytes:
        buf = io.BytesIO()
        self.image.save(buf, format="PNG", optimize=False)
        return buf.getvalue()

    def looks_blank(self) -> bool:
        """True if the image is (almost) a single colour — a symptom of failed capture."""
        small = self.image.convert("L").resize((64, 40))
        lo, hi = small.getextrema()
        return hi - lo < 4


def _cgimage_to_pil(img) -> Image.Image:
    import Quartz as Q

    w, h = Q.CGImageGetWidth(img), Q.CGImageGetHeight(img)
    bpr = Q.CGImageGetBytesPerRow(img)
    bpp = Q.CGImageGetBitsPerPixel(img)
    info = Q.CGImageGetBitmapInfo(img)
    alpha = info & Q.kCGBitmapAlphaInfoMask
    order = info & Q.kCGBitmapByteOrderMask
    data = Q.CGDataProviderCopyData(Q.CGImageGetDataProvider(img))
    if bpp == 32 and Q.CGImageGetBitsPerComponent(img) == 8:
        little = order == Q.kCGBitmapByteOrder32Little
        alpha_first = alpha in (Q.kCGImageAlphaPremultipliedFirst, Q.kCGImageAlphaFirst, Q.kCGImageAlphaNoneSkipFirst)
        raw = {(True, True): "BGRA", (False, False): "RGBA", (False, True): "ARGB", (True, False): "ABGR"}[
            (little, alpha_first)
        ]
        if raw in ("BGRA", "RGBA"):
            im = Image.frombuffer("RGBA", (w, h), bytes(data), "raw", raw, bpr, 1)
            return im.convert("RGB")
    # Unusual format: go through PNG encoding (slower but always correct).
    import AppKit

    rep = AppKit.NSBitmapImageRep.alloc().initWithCGImage_(img)
    png = rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})
    return Image.open(io.BytesIO(bytes(png))).convert("RGB")


def _capture_cg(region: Rect) -> Image.Image | None:
    import Quartz as Q

    rect = Q.CGRectMake(region.x, region.y, region.w, region.h)
    img = Q.CGWindowListCreateImage(
        rect,
        Q.kCGWindowListOptionOnScreenOnly,
        Q.kCGNullWindowID,
        Q.kCGWindowImageBestResolution,
    )
    if img is None:
        return None
    return _cgimage_to_pil(img)


def _capture_cli(region: Rect) -> Image.Image | None:
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        r = subprocess.run(
            ["screencapture", "-x", "-t", "png", "-R", f"{region.x:g},{region.y:g},{region.w:g},{region.h:g}", path],
            capture_output=True,
            timeout=10,
        )
        if r.returncode != 0 or os.path.getsize(path) == 0:
            return None
        with Image.open(path) as im:
            return im.convert("RGB")
    finally:
        os.unlink(path)


def capture(
    display: Display | int | None = None,
    *,
    region: Rect | None = None,
    all_displays: bool = False,
    max_long_side: int | None = DEFAULT_MAX_LONG_SIDE,
) -> Screenshot:
    """Capture a display (default: active one), an arbitrary global-point region, or all displays.

    ``max_long_side=None`` keeps native physical resolution.
    """
    permission_ok = warn_if_no_screen_recording()
    displays = list_displays()
    if region is None:
        if all_displays:
            region = Rect.union(d.bounds for d in displays)
        else:
            if display is None:
                display = active_display(displays)
            elif isinstance(display, int):
                display = displays[display]
            region = display.bounds

    if IS_WINDOWS:
        from .platform import windows as w32

        method = "mss"
        img = w32.capture_region(region)
    else:
        method = "cg"
        img = _capture_cg(region)
    if img is None and not IS_WINDOWS:
        method = "screencapture"
        img = _capture_cli(region)
    if img is None:
        raise RuntimeError(
            "screen capture failed" + ("" if permission_ok else " — " + SCREEN_RECORDING_HELP)
        )

    native = img.size
    w, h = fit_size(*native, max_long_side)
    if (w, h) != native:
        img = img.resize((w, h), Image.Resampling.LANCZOS)
    overlapping = [d for d in displays if d.bounds.intersection(region)]
    shot = Screenshot(img, Frame(region, w, h), native, overlapping, permission_ok, method)
    if shot.looks_blank():
        log.warning(
            "screenshot of %s looks blank (single colour).%s",
            region,
            "" if permission_ok else " " + SCREEN_RECORDING_HELP,
        )
    return shot


__all__ = [
    "Screenshot",
    "capture",
    "list_displays",
    "active_display",
    "cursor_position",
    "display_at",
    "screen_recording_granted",
    "accessibility_granted",
    "open_settings_pane",
    "SCREEN_RECORDING_HELP",
    "ACCESSIBILITY_HELP",
]
