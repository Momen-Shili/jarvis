"""Jarvis agent entrypoint. The IPC server and LangGraph loop arrive in milestones 3 and 5."""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    print("jarvis agent: not implemented yet (milestone 3). Try `uv run jarvis-demo`.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
