"""run_shell: run a shell command. Always approved by the user until milestone 4's allowlist."""

from __future__ import annotations

import os
import subprocess
from typing import Any

from ..llm.base import FunctionSpec

TIMEOUT_S = 60
OUTPUT_LIMIT = 4000

SPEC = FunctionSpec(
    name="run_shell",
    description=(
        "Run a zsh command in the user's home directory and return exit code, stdout and stderr. Use only "
        "when clearly simpler and safe (e.g. `open -a Safari`, `ls ~/Downloads`). Never delete files with "
        "rm; move them to the Trash with Finder instead. The user approves each command."
    ),
    parameters={
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "required": ["command"],
    },
)


def run_shell(command: str) -> dict[str, Any]:
    env = {k: v for k, v in os.environ.items() if k not in ("GEMINI_API_KEY", "GOOGLE_API_KEY")}
    r = subprocess.run(
        ["/bin/zsh", "-c", command],
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        cwd=os.path.expanduser("~"),
        env=env,
    )
    return {
        "exit_code": r.returncode,
        "stdout": r.stdout[-OUTPUT_LIMIT:],
        "stderr": r.stderr[-OUTPUT_LIMIT:],
    }
