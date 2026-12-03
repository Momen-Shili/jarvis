"""Import-level smoke test of the Windows backend on any OS (Win32 DLLs mocked).

Real behaviour must be verified on Windows; this only catches import-time and
name errors in code that cannot run on the development Mac."""

import ctypes
import sys
from unittest import mock

import pytest


@pytest.fixture
def fake_win32(monkeypatch):
    dll = mock.MagicMock(name="WinDLL")
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: dll, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    if not hasattr(ctypes, "WINFUNCTYPE"):
        monkeypatch.setattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)
    for m in [m for m in sys.modules if m.startswith("jarvis_agent.platform.win")]:
        monkeypatch.delitem(sys.modules, m)
    return dll


def test_windows_backend_imports_and_sends(fake_win32):
    from jarvis_agent.platform import windows as w

    fake_win32.SendInput.side_effect = lambda n, arr, size: n
    fake_win32.GetSystemMetrics.side_effect = lambda i: {76: -1920, 77: 0, 78: 3840, 79: 1080}[i]
    b = w.Win32Backend()
    b.key("cmd", True, frozenset({"cmd"}))
    b.unicode_char("é", True)
    b.unicode_char("😀", True)  # surrogate pair -> 2 inputs
    b.scroll(0, -300)
    b.mouse("down", 0, 0, "right", 1)
    counts = [c.args[0] for c in fake_win32.SendInput.call_args_list]
    assert counts == [1, 1, 2, 1, 1]
    fake_win32.SendInput.side_effect = lambda n, arr, size: 0
    with pytest.raises(OSError, match="administrator"):
        b.key("a", True, frozenset())
    w.release_stuck_keys()  # never raises


def test_uia_module_imports(fake_win32):
    from jarvis_agent.platform import win_uia

    assert win_uia.map_role("ButtonControl") == "AXButton"
    assert win_uia.map_role("FooControl") == "AXFoo"


def test_to_absolute_corners():
    from jarvis_agent.geometry import Rect
    from jarvis_agent.platform.win_keys import to_absolute

    vs = Rect(-1920, 0, 3840, 1080)
    assert to_absolute(-1920, 0, vs) == (0, 0)
    assert to_absolute(1919, 1079, vs) == (65535, 65535)
    assert to_absolute(0, 540, vs)[0] == round(1920 * 65535 / 3839)
