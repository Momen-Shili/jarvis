"""Windows backend: input (SendInput), displays, capture (mss), windows, processes.

UNTESTED ON REAL HARDWARE at the time of writing (developed on macOS); the pure
parts are unit-tested with mocks. Coordinates are physical pixels of the virtual
desktop: the process is made per-monitor DPI aware (v2) on import, so Win32,
UI Automation and mss all agree, and "points" == pixels (Display.scale == 1).

Every injected event carries ``JARVIS_EVENT_TAG`` in ``dwExtraInfo`` so the
human-override hook can tell our input from the user's.
"""

from __future__ import annotations

import ctypes
import logging
import os
from ctypes import wintypes

from ..geometry import Display, Rect
from .win_keys import EXTENDED, RELEASE_ON_STOP, to_absolute, vk_for

log = logging.getLogger("jarvis.windows")

JARVIS_EVENT_TAG = 0x4A41_5256

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

ULONG_PTR = ctypes.c_size_t

# --------------------------------------------------------------------------- #
# DPI awareness (must happen before any window/monitor call)
# --------------------------------------------------------------------------- #


def make_dpi_aware() -> str:
    try:  # Windows 10 1703+
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return "per-monitor-v2"
    except AttributeError:
        pass
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        return "per-monitor"
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
        return "system"
    except Exception:
        return "unaware"


DPI_MODE = make_dpi_aware()

# --------------------------------------------------------------------------- #
# SendInput structures
# --------------------------------------------------------------------------- #

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, KEYEVENTF_SCANCODE = 0x1, 0x2, 0x4, 0x8
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x4000, 0x8000
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
WHEEL_DELTA = 120
PIXELS_PER_NOTCH = 100.0  # rough: one wheel notch scrolls ~3 lines


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.GetSystemMetrics.restype = ctypes.c_int


def _send(*inputs: INPUT) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    n = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if n != len(inputs):
        err = ctypes.get_last_error()
        raise OSError(
            f"SendInput injected {n}/{len(inputs)} events (error {err}). If the target window "
            "runs as administrator, Jarvis must run as administrator too (UIPI)."
        )


def virtual_screen() -> Rect:
    gm = user32.GetSystemMetrics
    return Rect(gm(SM_XVIRTUALSCREEN), gm(SM_YVIRTUALSCREEN), gm(SM_CXVIRTUALSCREEN), gm(SM_CYVIRTUALSCREEN))


def _mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(dx, dy, ctypes.c_uint32(data).value, flags, 0, JARVIS_EVENT_TAG)
    return inp


def _key_input(vk: int, scan: int, flags: int) -> INPUT:
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(vk, scan, flags, 0, JARVIS_EVENT_TAG)
    return inp


_BUTTON_FLAGS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


class Win32Backend:
    """``actions.Backend`` implementation for Windows."""

    def __init__(self) -> None:
        self._vs = virtual_screen()

    def cursor_position(self) -> tuple[float, float]:
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return (float(pt.x), float(pt.y))

    def display_rects(self) -> list[Rect]:
        self._vs = virtual_screen()
        return [d.bounds for d in list_displays()]

    def mouse(self, kind: str, x: float, y: float, button: str, clicks: int) -> None:
        if kind in ("move", "drag"):
            ax, ay = to_absolute(x, y, self._vs)
            _send(_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay))
            # Absolute coordinates are quantised to 1/65536 of the desktop; snap exactly.
            cx, cy = self.cursor_position()
            if abs(cx - round(x)) > 1 or abs(cy - round(y)) > 1:
                user32.SetCursorPos(int(round(x)), int(round(y)))
            return
        down, up = _BUTTON_FLAGS.get(button, _BUTTON_FLAGS["left"])
        # Windows derives double-clicks from timing/position itself; `clicks` is unused.
        _send(_mouse_input(down if kind == "down" else up))

    def key(self, name: str, down: bool, mods: frozenset[str]) -> None:
        vk = vk_for(name)
        if vk is None:  # e.g. "fn" has no virtual key
            return
        scan = user32.MapVirtualKeyW(vk, 0)  # MAPVK_VK_TO_VSC
        flags = (0 if down else KEYEVENTF_KEYUP) | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED else 0)
        _send(_key_input(vk, scan, flags))

    def unicode_char(self, ch: str, down: bool) -> None:
        data = ch.encode("utf-16-le")
        units = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
        flags = KEYEVENTF_UNICODE | (0 if down else KEYEVENTF_KEYUP)
        _send(*[_key_input(0, u, flags) for u in units])

    def scroll(self, dx: int, dy: int) -> None:
        # Positive dy = scroll up (content moves down), as on macOS. WHEEL > 0 also scrolls up.
        if dy:
            _send(_mouse_input(MOUSEEVENTF_WHEEL, data=round(dy * WHEEL_DELTA / PIXELS_PER_NOTCH)))
        if dx:
            # macOS: positive dx scrolls left. HWHEEL > 0 scrolls right.
            _send(_mouse_input(MOUSEEVENTF_HWHEEL, data=round(-dx * WHEEL_DELTA / PIXELS_PER_NOTCH)))


def release_stuck_keys() -> None:
    """Emergency: key-up for every modifier and mouse-up for every button."""
    for vk in RELEASE_ON_STOP:
        try:
            _send(_key_input(vk, 0, KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED else 0)))
        except OSError:
            pass
    for _, up in _BUTTON_FLAGS.values():
        try:
            _send(_mouse_input(up))
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# Displays
# --------------------------------------------------------------------------- #

MONITORINFOF_PRIMARY = 1


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]


MonitorEnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                     ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)


def _rect(r: wintypes.RECT) -> Rect:
    return Rect(float(r.left), float(r.top), float(r.right - r.left), float(r.bottom - r.top))


def monitor_dpi_scale(hmon) -> float:
    try:
        x, y = wintypes.UINT(), wintypes.UINT()
        ctypes.WinDLL("shcore").GetDpiForMonitor(hmon, 0, ctypes.byref(x), ctypes.byref(y))
        return x.value / 96.0
    except Exception:
        return 1.0


def list_displays() -> list[Display]:
    """Monitors, primary first. Bounds in virtual-desktop pixels (may be negative)."""
    found = []

    def cb(hmon, _hdc, _lprc, _data):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            found.append((hmon, _rect(mi.rcMonitor), bool(mi.dwFlags & MONITORINFOF_PRIMARY), mi.szDevice))
        return True

    user32.EnumDisplayMonitors(None, None, MonitorEnumProc(cb), 0)
    found.sort(key=lambda t: (not t[2], t[1].x, t[1].y))
    out = []
    for i, (hmon, r, primary, dev) in enumerate(found):
        scale = monitor_dpi_scale(hmon)
        name = dev.replace("\\\\.\\", "") + (f" ({round(scale * 100)}%)" if scale != 1 else "")
        out.append(Display(id=int(hmon or 0), index=i, bounds=r, pixel_w=int(r.w), pixel_h=int(r.h),
                           is_main=primary, name=name))
    if not out:
        vs = virtual_screen()
        out.append(Display(0, 0, vs, int(vs.w), int(vs.h), True, "virtual screen"))
    return out


def cursor_position() -> tuple[float, float]:
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return (float(pt.x), float(pt.y))


# --------------------------------------------------------------------------- #
# Capture
# --------------------------------------------------------------------------- #

_mss = None


def capture_region(region: Rect):
    """Screenshot of a virtual-desktop rectangle as an RGB PIL image (via mss/BitBlt)."""
    global _mss
    import mss
    from PIL import Image

    if _mss is None:
        _mss = mss.mss()
    mon = {"left": int(region.x), "top": int(region.y), "width": int(region.w), "height": int(region.h)}
    shot = _mss.grab(mon)
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


# --------------------------------------------------------------------------- #
# Windows and processes
# --------------------------------------------------------------------------- #

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DWMWA_EXTENDED_FRAME_BOUNDS, DWMWA_CLOAKED = 9, 14
EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def window_text(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def window_pid(hwnd) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def window_rect(hwnd) -> Rect:
    r = wintypes.RECT()
    try:  # without the invisible resize borders
        if ctypes.WinDLL("dwmapi").DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS,
                                                         ctypes.byref(r), ctypes.sizeof(r)) == 0:
            return _rect(r)
    except Exception:
        pass
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return _rect(r)


def _cloaked(hwnd) -> bool:
    v = wintypes.DWORD()
    try:
        ctypes.WinDLL("dwmapi").DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:
        return False
    return bool(v.value)


def process_path(pid: int) -> str:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(h)


def process_name(pid: int) -> str:
    """'chrome' for C:\\...\\chrome.exe."""
    p = process_path(pid)
    return os.path.splitext(os.path.basename(p))[0] if p else ""


def top_windows() -> list[tuple[int, str, int, Rect]]:
    """Visible top-level windows front-to-back: (hwnd, title, pid, rect)."""
    out = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd) and not _cloaked(hwnd):
            title = window_text(hwnd)
            r = window_rect(hwnd)
            if title and r.w > 1 and r.h > 1:
                out.append((int(hwnd), title, window_pid(hwnd), r))
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return out


def foreground_window() -> int:
    return int(user32.GetForegroundWindow() or 0)


def bring_to_front(hwnd: int) -> bool:
    SW_RESTORE = 9
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    return bool(user32.SetForegroundWindow(hwnd))


# --------------------------------------------------------------------------- #
# Elevation (UIPI): a non-elevated Jarvis cannot drive an elevated window.
# --------------------------------------------------------------------------- #

TOKEN_QUERY, TOKEN_ELEVATION_CLASS = 0x0008, 20


def process_elevated(pid: int | None = None) -> bool | None:
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    if pid is None:
        h = kernel32.GetCurrentProcess()
        close = False
    else:
        h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        close = True
        if not h:
            return None
    tok = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(h, TOKEN_QUERY, ctypes.byref(tok)):
            return None
        elev = wintypes.DWORD()
        ret = wintypes.DWORD()
        ok = advapi32.GetTokenInformation(tok, TOKEN_ELEVATION_CLASS, ctypes.byref(elev),
                                          ctypes.sizeof(elev), ctypes.byref(ret))
        kernel32.CloseHandle(tok)
        return bool(elev.value) if ok else None
    finally:
        if close:
            kernel32.CloseHandle(h)


def uipi_blocked(pid: int) -> bool:
    """True if ``pid`` is elevated but Jarvis is not, so our input would be dropped."""
    return bool(process_elevated(pid)) and not process_elevated(None)
