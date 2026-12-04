"""run_shell: run a shell command (zsh on macOS, PowerShell on Windows).

Whether a command runs without asking is decided by the safety policy
(``safety.py``: per-OS allowlist + hard blocks), not here.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any

from ..llm.base import FunctionSpec
from ..platform import IS_WINDOWS

TIMEOUT_S = 60
OUTPUT_LIMIT = 4000
SECRET_ENV = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")

SHELL_NAME = "PowerShell" if IS_WINDOWS else "zsh"
_EXAMPLES = ("`Start-Process notepad`, `Get-ChildItem $HOME\\Downloads`" if IS_WINDOWS
             else "`open -a Safari`, `ls ~/Downloads`")
_TRASH = "the Recycle Bin" if IS_WINDOWS else "the Trash"

SPEC = FunctionSpec(
    name="run_shell",
    description=(
        f"Run a {SHELL_NAME} command in the user's home directory and return exit code, stdout and stderr. "
        f"Use only when clearly simpler and safe (e.g. {_EXAMPLES}). Never delete files permanently; "
        f"move them to {_TRASH} instead. Commands outside the user's allowlist need their approval."
    ),
    parameters={
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "required": ["command"],
    },
)


def shell_argv(command: str) -> list[str]:
    if IS_WINDOWS:
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command]
    return ["/bin/zsh", "-c", command]


def run_shell(command: str) -> dict[str, Any]:
    env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV}
    kw: dict[str, Any] = {}
    if IS_WINDOWS:
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    r = subprocess.run(
        shell_argv(command),
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        cwd=os.path.expanduser("~"),
        env=env,
        encoding="utf-8",
        errors="replace",
        **kw,
    )
    return {
        "exit_code": r.returncode,
        "stdout": r.stdout[-OUTPUT_LIMIT:],
        "stderr": r.stderr[-OUTPUT_LIMIT:],
    }
