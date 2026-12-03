"""`jarvis "task"`: run one task with Gemini Computer Use on this Mac.

    uv run jarvis "open Safari and search the weather in Tunis"
    uv run jarvis --model gemini-4-neon --max-steps 20 "…"

Ctrl-C once  -> pause after the current action (then Enter = continue, s = stop)
Ctrl-C twice -> stop immediately; held keys/buttons are released.

The IPC server for the control center replaces this entrypoint in milestone 5.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time
from pathlib import Path

from . import perception as P
from .actions import Hands
from .config import api_key, load_config
from .graph import AgentDeps, Controller, run_task
from .prompts import build_system_prompt
from .steplog import TaskLog, rotate, setup_logging
from .tools import ToolBox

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
    return emit


def ping(cfg, key: str) -> int:
    from .llm.gemini import GeminiProvider

    p = GeminiProvider(model=cfg.brain.model, api_key=key, thinking_level=cfg.brain.thinking_level,
                       request_timeout_s=min(cfg.brain.request_timeout_s, 60), max_retries=0)
    print(f"Pinging {cfg.brain.model}…", flush=True)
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
    ap.add_argument("--ping", action="store_true", help="check API key, model and latency with one tiny request")
    ap.add_argument("--model", help="override brain.model from config (disables fallback models)")
    ap.add_argument("--thinking", choices=["low", "medium", "high", "xhigh", "default"])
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
    if a.model:
        cfg.brain.model = a.model
        cfg.brain.fallback_models = []
    if a.thinking:
        cfg.brain.thinking_level = "" if a.thinking == "default" else a.thinking
    if a.max_steps:
        cfg.brain.max_steps = a.max_steps
    setup_logging(cfg.logging.dir, a.verbose)
    rotate(Path(cfg.logging.dir) / "tasks", cfg.logging.keep_days, cfg.logging.max_total_mb)

    key = api_key(cfg.brain.provider)
    if not key:
        print(f"{RED}GEMINI_API_KEY is not set.{RESET} Create a key at https://aistudio.google.com/apikey, then:\n"
              "  export GEMINI_API_KEY=...   (or add it to ~/.zshrc)", file=sys.stderr)
        return 2
    if a.ping:
        return ping(cfg, key)
    problems = []
    if not P.screen_recording_granted():
        problems.append(P.SCREEN_RECORDING_HELP)
    if not P.accessibility_granted():
        problems.append(P.ACCESSIBILITY_HELP)
    if problems:
        print(f"{RED}Missing macOS permissions:{RESET}\n\n" + "\n\n".join(problems), file=sys.stderr)
        return 2

    from .llm.gemini import GeminiProvider

    displays = P.list_displays()
    display = displays[a.display] if a.display is not None else P.active_display(displays)
    hands = Hands(speed=cfg.hands.speed)
    provider = GeminiProvider(
        model=cfg.brain.model, api_key=key, thinking_level=cfg.brain.thinking_level,
        temperature=cfg.brain.temperature, prompt_injection_detection=cfg.brain.prompt_injection_detection,
        price_input_per_mtok=cfg.brain.price_input_per_mtok, price_output_per_mtok=cfg.brain.price_output_per_mtok,
        image_format=cfg.brain.image_format, request_timeout_s=cfg.brain.request_timeout_s,
        fallback_models=cfg.brain.fallback_models,
        on_notice=lambda msg: print(f"\r\033[K{YELLOW}  {msg}{RESET}"),
    )
    tlog = TaskLog(cfg.logging.dir, task, thumbnail_side=cfg.logging.thumbnail_side)
    tlog.event("config", model=cfg.brain.model, thinking=cfg.brain.thinking_level, max_steps=cfg.brain.max_steps,
               display=display.name, display_bounds=display.bounds.__dict__)
    controller = Controller()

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

    deps = AgentDeps(
        provider=provider, hands=hands, tools=ToolBox(hands),
        capture=lambda: P.capture(display, max_long_side=cfg.brain.screenshot_max_side),
        confirm=cli_confirm, on_pause=cli_on_pause, log=tlog, config=cfg.brain,
        system_prompt=build_system_prompt(display, displays), controller=controller, emit=make_emit(),
    )

    print(f"{BOLD}Jarvis{RESET} · {cfg.brain.model} · {display.name or 'display'} · max {cfg.brain.max_steps} steps")
    print(f"Task: {task}")
    if a.countdown > 0:
        print(f"{DIM}Starting in {a.countdown:g}s — hands off the mouse. Ctrl-C pauses, twice stops.{RESET}")
        time.sleep(a.countdown)

    final = run_task(task, deps)
    status = final.get("status")
    usage = final.get("usage")
    color = GREEN if status == "done" else YELLOW
    print(f"\n{color}{BOLD}{status}{RESET} after {final.get('step', 0)} steps")
    if final.get("final_text"):
        print(final["final_text"])
    if usage:
        cost = provider.estimate_cost_usd(usage)
        cost_txt = f" · ~${cost:.4f}" if cost else ""
        print(f"{DIM}tokens in {usage.input_tokens:,} · out {usage.output_tokens:,} · "
              f"thinking {usage.thinking_tokens:,}{cost_txt}{RESET}")
    print(f"{DIM}log: {tlog.dir}{RESET}")
    return 0 if status == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
