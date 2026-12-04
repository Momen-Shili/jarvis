"""open_app / open_url: the two things a small model most often fumbles in the UI."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import webbrowser
from typing import Any
from urllib.parse import urlparse

from ..actions import Hands
from ..llm.base import FunctionSpec
from ..platform import IS_WINDOWS

OPEN_APP_SPEC = FunctionSpec(
    name="open_app",
    description="Open (or switch to) an application by name, e.g. 'Notepad', 'Chrome', 'Safari', 'Calculator'.",
    parameters={"type": "object", "properties": {"app": {"type": "string"}}, "required": ["app"]},
)
OPEN_URL_SPEC = FunctionSpec(
    name="open_url",
    description="Open a web address in the default browser, e.g. 'https://www.google.com/search?q=weather+Tunis'.",
    parameters={"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
)

# Friendly names -> Windows executables / URIs that Start-Process understands.
WIN_ALIASES = {
    "chrome": "chrome", "google chrome": "chrome", "edge": "msedge", "microsoft edge": "msedge",
    "firefox": "firefox", "notepad": "notepad", "calculator": "calc", "calc": "calc",
    "paint": "mspaint", "explorer": "explorer", "file explorer": "explorer", "files": "explorer",
    "word": "winword", "excel": "excel", "powerpoint": "powerpnt", "outlook": "outlook",
    "settings": "ms-settings:", "terminal": "wt", "cmd": "cmd", "command prompt": "cmd",
    "spotify": "spotify", "vscode": "code", "visual studio code": "code",
}


def normalize_url(url: str) -> str:
    url = url.strip()
    if not urlparse(url).scheme:
        url = "https://" + url
    scheme = urlparse(url).scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"only http(s) URLs can be opened, got {scheme!r}")
    return url


def open_url(url: str) -> dict[str, Any]:
    url = normalize_url(url)
    webbrowser.open(url, new=2)
    return {"opened": url}


def _start_menu(hands: Hands, name: str) -> None:
    """Human-like fallback: press Win, type the name, Enter."""
    hands.press("win")
    time.sleep(0.8)
    hands.type_text(name)
    time.sleep(0.8)
    hands.press("return")


def open_app(app: str, hands: Hands | None = None) -> dict[str, Any]:
    name = app.strip()
    if not name:
        raise ValueError("empty app name")
    if IS_WINDOWS:
        target = WIN_ALIASES.get(name.lower(), name)
        if target.endswith(":") or shutil.which(target) or os.path.exists(target):
            os.startfile(target)  # type: ignore[attr-defined]
            return {"opened": target, "method": "startfile"}
        r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", f"Start-Process '{target.replace(chr(39), '')}'"],
                           capture_output=True, text=True, timeout=20, creationflags=0x08000000)
        if r.returncode == 0:
            return {"opened": target, "method": "Start-Process"}
        if hands is None:
            raise RuntimeError(r.stderr.strip()[:300] or f"could not start {name}")
        _start_menu(hands, name)
        return {"opened": name, "method": "start menu search"}
    r = subprocess.run(["open", "-a", name], capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:300] or f"could not open {name}")
    return {"opened": name, "method": "open -a"}
