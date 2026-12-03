"""The agent loop as a LangGraph state graph.

    START -> observe -> verify -> plan -> safety -> act -> observe -> verify -> ...

- observe: screenshot of the active display; attached to the last tool result
- verify:  stop / pause / max_steps checks between steps (pause asks the user)
- plan:    one model turn (start, or send previous results)
- safety:  provider safety decisions + our always-approve functions
- act:     execute every call of the turn with human-like input

Everything external (model, screen, hands, user prompts, logging) comes in
through ``AgentDeps`` so the loop is testable with fakes.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from PIL import Image

from .actions import Cancelled, Hands, Interrupted
from .config import BrainConfig
from .executor import COMPUTER_ACTIONS, ActionError, ExecContext, execute_computer_action
from .geometry import Frame
from .llm.base import LLMProvider, ModelTurn, ToolCall, ToolResult, Usage
from .steplog import TaskLog
from .tools import NEEDS_APPROVAL, ToolBox

log = logging.getLogger("jarvis.graph")


class ShotLike(Protocol):
    image: Image.Image
    frame: Frame


class Controller:
    """Thread-safe pause/stop flags. The CLI (and later the IPC server) set them."""

    def __init__(self) -> None:
        self.pause_requested = threading.Event()
        self.stop_requested = threading.Event()

    def pause(self) -> None:
        self.pause_requested.set()

    def stop(self) -> None:
        self.stop_requested.set()


@dataclass
class AgentDeps:
    provider: LLMProvider
    hands: Hands
    tools: ToolBox
    capture: Callable[[], ShotLike]
    confirm: Callable[[str, dict], bool]  # (question, details) -> approved?
    on_pause: Callable[[], str]  # -> "continue" | "stop"
    log: TaskLog
    config: BrainConfig
    system_prompt: str
    controller: Controller = field(default_factory=Controller)
    emit: Callable[[str, dict], None] = lambda kind, data: None
    settle_s: float = 0.6
    # (screenshot) -> text view of the screen (numbered UI elements), for providers
    # with ``wants_observation``. Must also refresh ``tools.state["ax_tree"]``.
    observe_screen: Callable[[Any], str] | None = None
    # Extra safety gate: (call, shot) -> None | ("ask", reason) | ("block", reason).
    policy: Callable[[ToolCall, Any], tuple[str, str] | None] | None = None


class AgentState(TypedDict, total=False):
    task: str
    step: int
    shot: Any
    observation: str
    turn: ModelTurn | None
    results: list[ToolResult]
    status: str  # running | done | stopped | max_steps | blocked | denied | error
    final_text: str
    usage: Usage
    approvals: dict[str, bool]  # call id -> user decision for the current turn


class _StopWhileWaiting(Exception):
    pass


def _wait_interruptibly(fn: Callable[[], ModelTurn], deps: "AgentDeps", step: int) -> ModelTurn:
    """Run a blocking model call on a worker thread so stop works mid-request.

    Emits ``waiting`` once a second. On stop the request is abandoned (the
    daemon thread finishes or dies with the process).
    """
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as e:  # re-raised on the caller's thread
            box["error"] = e

    t = threading.Thread(target=run, name="jarvis-llm", daemon=True)
    t.start()
    t0 = time.time()
    last = 0
    while t.is_alive():
        t.join(0.1)
        if deps.controller.stop_requested.is_set():
            raise _StopWhileWaiting()
        elapsed = int(time.time() - t0)
        if elapsed > last:
            last = elapsed
            deps.emit("waiting", {"step": step, "elapsed": elapsed})
    if "error" in box:
        raise box["error"]
    return box["value"]


def _call_summary(c: ToolCall) -> dict:
    args = {k: v for k, v in c.args.items() if k not in ("intent", "safety_decision", "_blocked_reason")}
    return {"id": c.id, "name": c.name, "args": args, "intent": c.intent,
            "safety": c.safety.__dict__ if c.safety else None}


def build_graph(deps: AgentDeps):
    cfg = deps.config

    def observe(state: AgentState) -> dict:
        shot = deps.capture()
        step = state.get("step", 0)
        thumb = deps.log.thumbnail(step, shot.image)
        deps.log.event("observe", step=step, thumbnail=thumb, frame=shot.frame.__dict__.copy()
                       if hasattr(shot.frame, "__dict__") else str(shot.frame))
        results = state.get("results") or []
        observation = ""
        if deps.observe_screen is not None and getattr(deps.provider, "wants_observation", False):
            try:
                observation = deps.observe_screen(shot)
            except Exception as e:  # never fatal: the model still has the screenshot
                log.warning("observe_screen failed: %s", e)
                observation = f"(UI element list unavailable: {type(e).__name__}: {e})"
            deps.log.event("observation", step=step, chars=len(observation))
        if results:
            results[-1].screenshot = shot.image
            results[-1].observation = observation
        deps.emit("observe", {"step": step, "image": shot.image})
        return {"shot": shot, "results": results, "observation": observation}

    def verify(state: AgentState) -> dict:
        if deps.controller.stop_requested.is_set():
            return {"status": "stopped"}
        if state.get("step", 0) >= cfg.max_steps:
            return {"status": "max_steps"}
        if deps.controller.pause_requested.is_set():
            deps.log.event("paused", step=state.get("step", 0))
            deps.emit("paused", {})
            answer = deps.on_pause()
            deps.controller.pause_requested.clear()
            # Whatever the user did with the mouse while paused is not an override.
            deps.hands.interrupt.clear()
            try:
                deps.hands.expected_cursor = deps.hands.position()
            except Exception:
                pass
            deps.log.event("resumed" if answer == "continue" else "stopped_by_user", step=state.get("step", 0))
            if answer != "continue":
                return {"status": "stopped"}
        return {"status": "running"}

    def plan(state: AgentState) -> dict:
        step = state.get("step", 0) + 1
        t0 = time.time()
        if state.get("turn") is None:
            kw = {"observation": state.get("observation", "")} if getattr(deps.provider, "wants_observation", False) else {}
            call = lambda: deps.provider.start(state["task"], state["shot"].image,  # noqa: E731
                                               system_prompt=deps.system_prompt, functions=deps.tools.specs, **kw)
        else:
            results = state.get("results") or []
            call = lambda: deps.provider.send_results(results)  # noqa: E731
        try:
            turn = _wait_interruptibly(call, deps, step)
        except _StopWhileWaiting:
            deps.log.event("stopped_while_waiting", step=step, waited_s=round(time.time() - t0, 1))
            return {"status": "stopped", "final_text": "Stopped while waiting for the model."}
        usage = state.get("usage") or Usage()
        usage += turn.usage
        cost = deps.provider.estimate_cost_usd(usage)
        deps.log.event("model_turn", step=step, latency_s=round(time.time() - t0, 2),
                       text=turn.text, calls=[_call_summary(c) for c in turn.calls],
                       blocked=turn.blocked_reason or None,
                       usage=turn.usage.__dict__, total_usage=usage.__dict__, est_cost_usd=round(cost, 5))
        deps.emit("model_turn", {"step": step, "turn": turn, "usage": usage, "cost": cost})
        out: dict = {"step": step, "turn": turn, "usage": usage, "results": []}
        if turn.blocked_reason:
            out.update(status="blocked", final_text=turn.blocked_reason)
        elif turn.done:
            out.update(status="done", final_text=turn.text)
        return out

    def safety(state: AgentState) -> dict:
        turn = state["turn"]
        assert turn is not None
        approvals: dict[str, bool] = {}
        for c in turn.calls:
            if c.safety and c.safety.blocked:
                deps.log.event("blocked", step=state["step"], call=_call_summary(c))
                return {"status": "blocked", "final_text": f"Blocked by safety check: {c.safety.explanation}"}
            reason = None
            verdict = deps.policy(c, state.get("shot")) if deps.policy else None
            if verdict and verdict[0] == "block":
                deps.log.event("blocked", step=state["step"], call=_call_summary(c), reason=verdict[1])
                deps.emit("blocked", {"call": c, "reason": verdict[1]})
                approvals[c.id] = False
                c.args["_blocked_reason"] = verdict[1]
                continue
            if c.safety and c.safety.needs_confirmation:
                reason = f"Model safety check: {c.safety.explanation or 'confirmation required'}"
            elif verdict and verdict[0] == "ask":
                reason = verdict[1]
            elif deps.policy is None and c.name in NEEDS_APPROVAL:
                reason = f"{c.name} always needs your approval"
            if reason is None:
                continue
            details = _call_summary(c)
            ok = deps.confirm(reason, details)
            approvals[c.id] = ok
            deps.log.event("approval", step=state["step"], call=details, reason=reason, approved=ok)
            deps.emit("approval", {"call": c, "approved": ok})
            if not ok and c.safety and c.safety.needs_confirmation:
                # Docs: when the user declines a require_confirmation action, halt.
                return {"status": "denied", "final_text": f"You declined: {c.intent or c.name}"}
        return {"approvals": approvals}

    def act(state: AgentState) -> dict:
        turn = state["turn"]
        assert turn is not None
        approvals = state.get("approvals") or {}
        ctx = ExecContext(frame=state["shot"].frame, hands=deps.hands)
        results: list[ToolResult] = []
        status = "running"
        for c in turn.calls:
            if deps.controller.stop_requested.is_set():
                status = "stopped"
                break
            res = ToolResult(call=c, safety_acknowledged=bool(c.safety and c.safety.needs_confirmation))
            deps.emit("action", {"step": state["step"], "call": c})
            try:
                if "_blocked_reason" in c.args:
                    res.error = (f"Blocked by the user's safety rules: {c.args['_blocked_reason']}. "
                                 "Do not retry it; choose another way or finish and explain.")
                elif approvals.get(c.id) is False:
                    res.error = "The user declined this action. Do not retry it; choose another way or finish."
                elif c.name in COMPUTER_ACTIONS:
                    res.output = execute_computer_action(c, ctx)
                elif c.name in deps.tools.names:
                    res.output = deps.tools.run(c)
                else:
                    res.error = f"unknown function {c.name!r}"
            except Interrupted:
                # Human override: stop acting, pause, and let the user decide (verify node).
                status = "interrupted"
                res.error = "The user took over the mouse/keyboard; the task was paused."
                deps.controller.pause()
                deps.hands.interrupt.clear()
                deps.emit("human_override", {"step": state["step"]})
            except Cancelled:
                status = "stopped"
                res.error = "stopped by user"
            except (ActionError, ValueError, KeyError, TimeoutError, LookupError, RuntimeError) as e:
                res.error = f"{type(e).__name__}: {e}"
            except Exception as e:  # never let one action kill the loop
                log.exception("action failed")
                res.error = f"{type(e).__name__}: {e}"
            deps.log.event("action", step=state["step"], call=_call_summary(c),
                           output=res.output, error=res.error)
            deps.emit("action_result", {"step": state["step"], "result": res})
            results.append(res)
            if status in ("stopped", "interrupted"):
                break
        deps.hands.release_all()
        if status == "interrupted":
            deps.log.event("human_override", step=state["step"])
            status = "running"  # observe -> verify pauses and asks the user
        if status == "running":
            time.sleep(deps.settle_s)  # let the UI settle before the next screenshot
        return {"results": results, "status": status}

    def route_after_plan(state: AgentState) -> str:
        return "safety" if state.get("status") == "running" else END

    def route_running(next_node: str):
        return lambda state: next_node if state.get("status") == "running" else END

    g = StateGraph(AgentState)
    g.add_node("observe", observe)
    g.add_node("verify", verify)
    g.add_node("plan", plan)
    g.add_node("safety", safety)
    g.add_node("act", act)
    g.add_edge(START, "observe")
    g.add_edge("observe", "verify")
    g.add_conditional_edges("verify", route_running("plan"), ["plan", END])
    g.add_conditional_edges("plan", route_after_plan, ["safety", END])
    g.add_conditional_edges("safety", route_running("act"), ["act", END])
    g.add_conditional_edges("act", route_running("observe"), ["observe", END])
    return g.compile()


def run_task(task: str, deps: AgentDeps) -> AgentState:
    graph = build_graph(deps)
    state: AgentState = {"task": task, "step": 0, "turn": None, "results": [], "status": "running",
                         "final_text": "", "usage": Usage()}
    try:
        final = graph.invoke(state, config={"recursion_limit": deps.config.max_steps * 6 + 20})
    except Cancelled:
        final = {**state, "status": "stopped"}
    except Exception as e:
        log.exception("agent loop crashed")
        deps.log.event("error", error=f"{type(e).__name__}: {e}")
        final = {**state, "status": "error", "final_text": f"{type(e).__name__}: {e}"}
    finally:
        deps.hands.release_all()
    usage = final.get("usage") or Usage()
    deps.log.event("task_done", status=final.get("status"), final_text=final.get("final_text", ""),
                   steps=final.get("step", 0), total_usage=usage.__dict__,
                   est_cost_usd=round(deps.provider.estimate_cost_usd(usage), 5))
    deps.emit("task_done", {"state": final})
    return final
