"""Wire config -> provider, hands, tools, safety, memory, modules -> AgentDeps.

Shared by the ``jarvis`` CLI and the control-center server so both run tasks
exactly the same way.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from . import accessibility as ax
from . import perception as P
from .actions import Hands
from .config import Config, api_key
from .geometry import Display, fit_size
from .graph import AgentDeps, Controller
from .llm.base import LLMProvider
from .memory import Memory, ollama_embedder
from .modules import Module, apply_module_settings, disabled_tools, extra_prompt, load_modules, setting
from .observation import make_observer
from .override import OverrideWatcher
from .prompts import build_json_prompt, build_system_prompt
from .safety import SafetyPolicy, make_context_fn
from .steplog import TaskLog
from .tools import ToolBox


class SetupError(RuntimeError):
    """Something the user must fix before a task can run (shown verbatim)."""


def make_provider(cfg: Config, on_notice: Callable[[str], None] = lambda s: None) -> LLMProvider:
    b = cfg.brain
    if b.provider == "ollama":
        from .llm.ollama import OllamaProvider

        return OllamaProvider(
            model=b.model, host=b.ollama_host, num_ctx=b.num_ctx,
            temperature=0.1 if b.temperature is None else b.temperature,
            keep_alive=b.keep_alive, timeout_s=b.request_timeout_s, coordinate_mode=b.coordinate_mode,
            history_turns=b.history_turns, image_format=b.image_format, on_notice=on_notice,
        )
    if b.provider == "gemini":
        from .llm.gemini import GeminiProvider

        key = api_key("gemini")
        if not key:
            raise SetupError("GEMINI_API_KEY is not set (Settings -> Brain, or export it in the shell).")
        return GeminiProvider(
            model=b.model, api_key=key, thinking_level=b.thinking_level, temperature=b.temperature,
            prompt_injection_detection=b.prompt_injection_detection,
            price_input_per_mtok=b.price_input_per_mtok, price_output_per_mtok=b.price_output_per_mtok,
            image_format=b.image_format, request_timeout_s=b.request_timeout_s,
            fallback_models=b.fallback_models, on_notice=on_notice,
        )
    raise SetupError(f"unknown brain.provider {b.provider!r} (use 'ollama' or 'gemini')")


def permission_problems() -> list[str]:
    problems = []
    if not P.screen_recording_granted():
        problems.append(P.SCREEN_RECORDING_HELP)
    if not P.accessibility_granted():
        problems.append(P.ACCESSIBILITY_HELP)
    return problems


def make_memory(cfg: Config) -> Memory | None:
    if not cfg.memory.enabled:
        return None
    emb = ollama_embedder(cfg.memory.embedding_model, cfg.brain.ollama_host) if cfg.memory.embedding_model else None
    return Memory(cfg.memory.db_path or None, embedder=emb)


@dataclass
class Session:
    task_id: str
    task: str
    deps: AgentDeps
    tlog: TaskLog
    display: Display
    watcher: OverrideWatcher | None
    memory: Memory | None
    task_with_context: str


def build_session(
    cfg: Config,
    task: str,
    *,
    confirm: Callable[[str, dict], bool],
    on_pause: Callable[[], str],
    emit: Callable[[str, dict], None],
    controller: Controller | None = None,
    hands: Hands | None = None,
    display_index: int | None = None,
    provider: LLMProvider | None = None,
    memory: Memory | None = None,
    mods: dict[str, Module] | None = None,
    on_notice: Callable[[str], None] = lambda s: None,
) -> Session:
    mods = mods if mods is not None else load_modules()
    apply_module_settings(cfg, mods)
    provider = provider or make_provider(cfg, on_notice)
    hands = hands or Hands(speed=cfg.hands.speed)
    hands.cancel.clear()
    hands.interrupt.clear()
    hands.on_planned_path = lambda pts: emit("planned_cursor_path", {"points": pts})

    displays = P.list_displays()
    display = displays[display_index] if display_index is not None else P.active_display(displays)

    tools = ToolBox(hands, disabled=disabled_tools(cfg, mods))
    if getattr(provider, "wants_observation", False):
        coord = getattr(provider, "coord_mode", "grid")
        img_size = fit_size(display.pixel_w, display.pixel_h, cfg.brain.screenshot_max_side)
        system_prompt = build_json_prompt(display, displays, coord_mode=coord, image_size=img_size)
        observe = make_observer(tools.state, lambda: getattr(provider, "coord_mode", "grid"))
    else:
        system_prompt = build_system_prompt(display, displays)
        observe = None
    extra = extra_prompt(cfg, mods)
    if extra:
        system_prompt += "\n\n" + extra

    policy = SafetyPolicy(cfg.safety, make_context_fn(tools.state, lambda: ax.frontmost_app().name))

    task_with_context = task
    if memory is not None:
        ctx = memory.context_for(task, cfg.memory.recall_limit)
        if ctx:
            task_with_context = f"{task}\n\n{ctx}"

    tlog = TaskLog(cfg.logging.dir, task, thumbnail_side=cfg.logging.thumbnail_side)
    tlog.event("config", provider=cfg.brain.provider, model=cfg.brain.model, max_steps=cfg.brain.max_steps,
               safety_level=cfg.safety.level, display=display.name, display_bounds=display.bounds.__dict__,
               disabled_tools=sorted(tools.disabled))

    watcher = None
    if cfg.hands.human_override:
        threshold = float(setting(cfg, "human-override", "threshold_px", mods) or 12)
        watcher = OverrideWatcher(hands, threshold=threshold)

    deps = AgentDeps(
        provider=provider, hands=hands, tools=tools,
        capture=lambda: P.capture(display, max_long_side=cfg.brain.screenshot_max_side),
        confirm=confirm, on_pause=on_pause, log=tlog, config=cfg.brain,
        system_prompt=system_prompt, controller=controller or Controller(), emit=emit,
        observe_screen=observe, policy=policy,
    )
    return Session(tlog.task_id, task, deps, tlog, display, watcher, memory, task_with_context)


def run_session(s: Session) -> dict[str, Any]:
    from .graph import run_task

    if s.memory is not None:
        s.memory.task_started(s.task_id, s.task, getattr(s.deps.provider, "model", ""), str(s.tlog.dir))
    if s.watcher:
        s.watcher.start()
    try:
        final = run_task(s.task_with_context, s.deps)
    finally:
        if s.watcher:
            s.watcher.stop()
    if s.memory is not None:
        s.memory.task_finished(s.task_id, str(final.get("status")), str(final.get("final_text", "")),
                               int(final.get("step", 0)))
    return final
