"""Find, install, start Ollama and download models, for the setup wizard.

Everything here runs only when the user clicks the matching button in the
control center. ``pull`` streams POST /api/pull (docs.ollama.com/api/pull).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable

DOWNLOAD_PAGE = "https://ollama.com/download"


def ollama_exe() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    candidates = []
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))
        candidates.append(Path(local) / "Programs" / "Ollama" / "ollama.exe")
    elif sys.platform == "darwin":
        candidates += [Path("/Applications/Ollama.app/Contents/Resources/ollama"), Path("/usr/local/bin/ollama")]
    return next((str(p) for p in candidates if p.exists()), None)


def _get(host: str, path: str, timeout: float = 3.0) -> dict | None:
    try:
        with urllib.request.urlopen(host.rstrip("/") + path, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def status(host: str) -> dict[str, Any]:
    ver = _get(host, "/api/version")
    tags = _get(host, "/api/tags") if ver else None
    return {
        "installed": bool(ollama_exe()) or bool(ver),
        "running": ver is not None,
        "version": (ver or {}).get("version", ""),
        "models": [m.get("name", "") for m in (tags or {}).get("models", [])],
        "host": host,
    }


def start(host: str, wait_s: float = 20.0) -> dict[str, Any]:
    """Start the Ollama app/server if it is installed but not running."""
    if status(host)["running"]:
        return {"ok": True, "message": "Ollama is already running"}
    flags = 0x08000000 | 0x00000008 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW | DETACHED_PROCESS
    try:
        if sys.platform == "darwin" and Path("/Applications/Ollama.app").exists():
            subprocess.Popen(["open", "-a", "Ollama"])
        else:
            app = None
            if sys.platform == "win32":
                local = os.environ.get("LOCALAPPDATA", "")
                cand = Path(local) / "Programs" / "Ollama" / "ollama app.exe"
                app = str(cand) if cand.exists() else None
            exe = app or ollama_exe()
            if not exe:
                return {"ok": False, "message": "Ollama is not installed"}
            args = [exe] if app else [exe, "serve"]
            subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    except OSError as e:
        return {"ok": False, "message": f"could not start Ollama: {e}"}
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if status(host)["running"]:
            return {"ok": True, "message": "Ollama started"}
        time.sleep(0.5)
    return {"ok": False, "message": "Ollama did not start within 20 s; start it from the Start menu"}


def install(on_line: Callable[[str], None] = lambda s: None) -> dict[str, Any]:
    """Windows: install with winget (the user clicked 'Install Ollama'). Elsewhere: open the download page."""
    if sys.platform == "win32" and shutil.which("winget"):
        cmd = ["winget", "install", "--id", "Ollama.Ollama", "-e", "--silent",
               "--accept-package-agreements", "--accept-source-agreements"]
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 encoding="utf-8", errors="replace", creationflags=0x08000000)
            assert p.stdout is not None
            for line in p.stdout:
                line = line.strip()
                if line and not set(line) <= set("-\\|/ █▒"):
                    on_line(line[:200])
            code = p.wait(timeout=1800)
        except (OSError, subprocess.SubprocessError) as e:
            return {"ok": False, "message": f"winget failed: {e}", "opened_page": False}
        if code == 0 and ollama_exe():
            return {"ok": True, "message": "Ollama installed", "opened_page": False}
        webbrowser.open(DOWNLOAD_PAGE)
        return {"ok": False, "message": f"winget exited with code {code}; opened {DOWNLOAD_PAGE}", "opened_page": True}
    webbrowser.open(DOWNLOAD_PAGE)
    return {"ok": False, "message": f"Opened {DOWNLOAD_PAGE}: install Ollama, then come back", "opened_page": True}


def pull(host: str, model: str, on_progress: Callable[[dict[str, Any]], None],
         cancelled: Callable[[], bool] = lambda: False) -> dict[str, Any]:
    """Stream POST /api/pull; calls on_progress({status, completed, total})."""
    body = json.dumps({"model": model, "stream": True}).encode()
    req = urllib.request.Request(host.rstrip("/") + "/api/pull", data=body,
                                 headers={"Content-Type": "application/json"})
    last = 0.0
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            for raw in r:
                if cancelled():
                    return {"ok": False, "message": "cancelled"}
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                msg = json.loads(line)
                if "error" in msg:
                    return {"ok": False, "message": str(msg["error"])}
                now = time.time()
                final = msg.get("status") == "success"
                if final or now - last > 0.25:
                    last = now
                    on_progress({"status": msg.get("status", ""), "completed": int(msg.get("completed") or 0),
                                 "total": int(msg.get("total") or 0)})
                if final:
                    return {"ok": True, "message": f"{model} is ready"}
    except urllib.error.HTTPError as e:
        return {"ok": False, "message": f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:200]}"}
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"ok": False, "message": f"download failed: {e}"}
    return {"ok": False, "message": "the download ended unexpectedly"}
