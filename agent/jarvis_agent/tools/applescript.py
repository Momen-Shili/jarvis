"""run_applescript: drive scriptable apps directly. Always approved by the user (milestone 3)."""

from __future__ import annotations

import subprocess
from typing import Any

from ..llm.base import FunctionSpec

TIMEOUT_S = 30
OUTPUT_LIMIT = 4000

SPEC = FunctionSpec(
    name="run_applescript",
    description=(
        "Run an AppleScript with osascript and return its output. Use it when it is clearly simpler than "
        "clicking (e.g. opening an app, getting a window list, setting a Music volume). The user approves "
        "each script before it runs."
    ),
    parameters={
        "type": "object",
        "properties": {"script": {"type": "string", "description": "AppleScript source"}},
        "required": ["script"],
    },
)


def run_applescript(script: str) -> dict[str, Any]:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=TIMEOUT_S)
    return {
        "exit_code": r.returncode,
        "stdout": r.stdout[-OUTPUT_LIMIT:],
        "stderr": r.stderr[-OUTPUT_LIMIT:],
    }
