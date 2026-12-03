"""`jarvis "task"`: run one task from the terminal (macOS or Windows).

    uv run jarvis "open Notepad and write a haiku about the sea"
    uv run jarvis --model qwen3-vl:8b --max-steps 20 "..."
    uv run jarvis --ping            (check Ollama + the model)
    uv run jarvis-bench             (compare your installed vision models)

Ctrl-C once  -> pause after the current action (then Enter = continue, s = stop)
Ctrl-C twice -> stop immediately; held keys/buttons are released.
Moving the mouse yourself during a task also pauses it (human override).

The control center runs the agent through ``jarvis-server`` instead.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time
from pathlib import Path

from .actions import Hands
from .config import load_config
from .graph import Controller
from .runtime import SetupError, build_session, make_memory, make_provider, permission_problems, run_session
from .steplog import rotate, setup_logging

DIM, BOLD, RED, GREEN, YELLOW, RESET = "\033[2m", "\033[1m", "\033[31m", "\033[32m", "\033[33m", "\033[0m"


def _short(args: dict, limit: int = 90) -> str:
    s = json.dumps({k: v for k, v in args.items() if k not in ("intent", "safety_decision")}, ensure_ascii=False)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def cli_confirm(reason: str, details: dict) -> bool:
    print(f"\n{YELLOW}{BOLD}Approval needed{RESET}{YELLOW}: {reason}{RESET}")
    if details.get("intent"):
        print(f"  intent : {details['intent']}")
    print(f"  action : {details['name']} {json.dumps(details.get('args', {}), ensure_ascii=False, indent=None)}")
    try:
        return input("  Approve? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def cli_on_pause() -> str:
    try:
        ans = input(f"\n{YELLOW}Paused.{RESET} Enter = continue, s = stop: ").strip().lower()
    except EOFError:
        return "stop"
    return "stop" if ans.startswith("s") else "continue"


def make_emit():
    def emit(kind: str, data: dict) -> None:
        if kind == "waiting":
            print(f"\r{DIM}  thinking… {data['elapsed']}s{RESET}\033[K", end="", flush=True)
            return
        print("\r\033[K", end="")  # clear the thinking line
        if kind == "model_turn":
            turn, step = data["turn"], data["step"]
            if turn.text and turn.calls:
                print(f"{DIM}[{step}] {turn.text}{RESET}")
            for c in turn.calls:
                flag = f" {YELLOW}[{c.safety.decision}]{RESET}" if c.safety else ""
                intent = f" — {c.intent}" if c.intent else ""
                print(f"{BOLD}[{step}]{RESET} {c.name} {DIM}{_short(c.args)}{RESET}{intent}{flag}")
        elif kind == "action_result":
            r = data["result"]
            if r.error:
                print(f"      {RED}✗ {r.error}{RESET}")
        elif kind == "approval":
            print(f"      {'approved' if data['approved'] else 'declined'}")
        elif kind == "blocked":
            print(f"      {RED}blocked: {data['reason']}{RESET}")
        elif kind == "human_override":
            print(f"{YELLOW}You moved the mouse — pausing.{RESET}")
    return emit


def ping(cfg) -> int:
    try:
        p = make_provider(cfg)
    except SetupError as e:
        print(f"{RED}{e}{RESET}")
        return 2
    print(f"Pinging {cfg.brain.provider}:{cfg.brain.model}…", flush=True)
    t0 = time.time()
    try:
        text, usage = p.ping()
    except Exception as e:
        print(f"{RED}failed after {time.time() - t0:.1f}s:{RESET} {type(e).__name__}: {e}")
        return 1
    print(f"{GREEN}ok{RESET} in {time.time() - t0:.1f}s · reply: {text!r} · "
          f"tokens in {usage.input_tokens} out {usage.output_tokens}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="jarvis", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("task", nargs="*", help="what Jarvis should do")
    ap.add_argument("--ping", action="store_true", help="check the model server and model with one tiny request")
    ap.add_argument("--provider", choices=["ollama", "gemini"])
    ap.add_argument("--model", help="override brain.model from config (disables Gemini fallback models)")
    ap.add_argument("--safety", choices=["strict", "normal", "autonomous"], help="override safety.level")
    ap.add_argument("--thinking", choices=["low", "medium", "high", "xhigh", "default"], help="Gemini only")
    ap.add_argument("--max-steps", type=int)
    ap.add_argument("--display", type=int, help="display index (see `jarvis-perceive displays`)")
    ap.add_argument("--countdown", type=float, default=3, help="seconds before starting")
    ap.add_argument("--config", help="path to config.toml")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    task = " ".join(a.task)
    if not task and not a.ping:
        ap.error("give a task, or use --ping")

    cfg = load_config(a.config)
    if a.provider:
        cfg.brain.provider = a.provider
    if a.model:
        cfg.brain.model = a.model
        cfg.brain.fallback_models = []
    if a.safety:
        cfg.safety.level = a.safety
    if a.thinking:
        cfg.brain.thinking_level = "" if a.thinking == "default" else a.thinking
    if a.max_steps:
        cfg.brain.max_steps = a.max_steps
    setup_logging(cfg.logging.dir, a.verbose)
    rotate(Path(cfg.logging.dir) / "tasks", cfg.logging.keep_days, cfg.logging.max_total_mb)

    if a.ping:
        return ping(cfg)
    problems = permission_problems()
    if problems:
        print(f"{RED}Missing permissions:{RESET}\n\n" + "\n\n".join(problems), file=sys.stderr)
        return 2

    hands = Hands(speed=cfg.hands.speed)
    controller = Controller()
    notice = lambda msg: print(f"\r\033[K{YELLOW}  {msg}{RESET}")  # noqa: E731
    try:
        provider = make_provider(cfg, notice)
        if hasattr(provider, "check"):
            provider.check()
        session = build_session(cfg, task, confirm=cli_confirm, on_pause=cli_on_pause, emit=make_emit(),
                                controller=controller, hands=hands, display_index=a.display,
                                provider=provider, memory=make_memory(cfg), on_notice=notice)
    except Exception as e:
        print(f"{RED}{type(e).__name__}: {e}{RESET}", file=sys.stderr)
        return 2

    def on_sigint(signum, frame):
        if controller.stop_requested.is_set():
            hands.release_all()
            print(f"\n{RED}Force quit.{RESET}")
            os._exit(130)
        if controller.pause_requested.is_set():
            controller.stop()
            hands.cancel.set()
            print(f"\n{RED}Stopping now.{RESET}")
        else:
            controller.pause()
            print(f"\n{YELLOW}Pausing after the current action… (Ctrl-C again to stop now){RESET}")

    signal.signal(signal.SIGINT, on_sigint)

    d = session.display
    print(f"{BOLD}Jarvis{RESET} · {cfg.brain.provider}:{cfg.brain.model} · {d.name or 'display'} · "
          f"safety {cfg.safety.level} · max {cfg.brain.max_steps} steps")
    print(f"Task: {task}")
    if a.countdown > 0:
        print(f"{DIM}Starting in {a.countdown:g}s — hands off the mouse. Ctrl-C pauses, twice stops.{RESET}")
        time.sleep(a.countdown)

    final = run_session(session)
    status = final.get("status")
    usage = final.get("usage")
    color = GREEN if status == "done" else YELLOW
    print(f"\n{color}{BOLD}{status}{RESET} after {final.get('step', 0)} steps")
    if final.get("final_text"):
        print(final["final_text"])
    if usage:
        cost = session.deps.provider.estimate_cost_usd(usage)
        cost_txt = f" · ~${cost:.4f}" if cost else ""
        print(f"{DIM}tokens in {usage.input_tokens:,} · out {usage.output_tokens:,}{cost_txt}{RESET}")
    print(f"{DIM}log: {session.tlog.dir}{RESET}")
    return 0 if status == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
