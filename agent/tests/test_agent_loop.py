"""Executor + LangGraph loop with a scripted fake model, fake screen and fake hands."""

import json
import random

import pytest
from PIL import Image

from jarvis_agent.actions import Hands
from jarvis_agent.config import BrainConfig
from jarvis_agent.executor import ActionError, ExecContext, execute_computer_action, normalize_key
from jarvis_agent.geometry import Frame, Rect
from jarvis_agent.graph import AgentDeps, Controller, run_task
from jarvis_agent.llm.base import LLMProvider, ModelTurn, SafetyDecision, ToolCall, Usage
from jarvis_agent.steplog import TaskLog, redact, rotate
from jarvis_agent.tools import ToolBox

from test_actions import FakeBackend

# A secondary display left of the main one, captured at half resolution.
REGION = Rect(-1920, -300, 1920, 1080)


class Shot:
    def __init__(self):
        self.image = Image.new("RGB", (960, 540), (30, 30, 30))
        self.frame = Frame(REGION, 960, 540)


def make_hands():
    be = FakeBackend(pos=(-1000.0, 0.0), rects=[Rect(0, 0, 1470, 956), REGION])
    return Hands(be, rng=random.Random(0), sleep=lambda s: None), be


def ctx():
    hands, be = make_hands()
    return ExecContext(frame=Frame(REGION, 960, 540), hands=hands, sleep=lambda s: None), be


def call(name, **args):
    return ToolCall(id=f"c-{name}", name=name, args=args, intent=args.get("intent", ""))


# ---- executor ------------------------------------------------------------ #


def test_click_maps_grid_to_global_points_on_negative_display():
    c, be = ctx()
    out = execute_computer_action(call("click", x=500, y=500), c)
    assert out["clicked_at_points"] == [-960.0, 240.0]
    downs = [e for e in be.events if e[1] == "down"]
    assert downs == [("mouse", "down", -960, 240, "left", 1)]


def test_grid_corners_and_clamping():
    c, be = ctx()
    out = execute_computer_action(call("move", x=0, y=0), c)
    assert out["cursor_at_points"] == [-1920.0, -300.0]
    out = execute_computer_action(call("move", x=5000, y=-3), c)
    assert out["cursor_at_points"] == [round(-1920 + 999 / 1000 * 1920, 1), -300.0]


@pytest.mark.parametrize("name,count,button", [
    ("double_click", 2, "left"), ("triple_click", 3, "left"),
    ("right_click", 1, "right"), ("middle_click", 1, "middle"),
])
def test_click_variants(name, count, button):
    c, be = ctx()
    execute_computer_action(call(name, x=100, y=100), c)
    downs = [e for e in be.events if e[1] == "down"]
    assert len(downs) == count and {e[4] for e in downs} == {button}


def test_type_with_enter_and_hotkey():
    c, be = ctx()
    execute_computer_action(call("type", text="hi", press_enter=True), c)
    chars = [e[1] for e in be.events if e[0] == "char" and e[2]]
    assert chars == ["h", "i"] and ("key", "return", True, frozenset()) in be.events
    be.events.clear()
    execute_computer_action(call("hotkey", keys=["Meta", "Shift", "t"]), c)
    assert [e[1:3] for e in be.events][:3] == [("win", True), ("shift", True), ("t", True)]


@pytest.mark.parametrize("key,expected", [
    ("Enter", "return"), ("Meta", "win"), ("Cmd", "cmd"), ("Control", "ctrl"), ("ArrowLeft", "left"),
    ("Backspace", "backspace"), ("Delete", "forwarddelete"), ("Escape", "escape"), ("a", "a"),
    ("Page_Down", "pagedown"),
])
def test_key_names(key, expected):
    assert normalize_key(key) == expected


def test_press_key_combo_string_and_symbol():
    c, be = ctx()
    execute_computer_action(call("press_key", key="Meta+a"), c)
    assert ("win", True) in [e[1:3] for e in be.events]
    be.events.clear()
    execute_computer_action(call("press_key", key="@"), c)
    assert be.events[0] == ("char", "@", True)


def test_scroll_direction_and_position():
    c, be = ctx()
    execute_computer_action(call("scroll", x=500, y=500, direction="down", magnitude_in_pixels=400), c)
    assert sum(e[2] for e in be.events if e[0] == "scroll") == -400
    assert be.pos == (-960, 240)
    with pytest.raises(ActionError):
        execute_computer_action(call("scroll", x=1, y=1, direction="sideways"), c)


def test_drag_and_drop_and_key_hold():
    c, be = ctx()
    execute_computer_action(call("drag_and_drop", start_x=100, start_y=100, end_x=900, end_y=900), c)
    kinds = [e[1] for e in be.events if e[0] == "mouse"]
    assert "drag" in kinds and kinds[-1] == "up"
    execute_computer_action(call("key_down", key="Shift"), c)
    assert c.hands._held_keys
    execute_computer_action(call("key_up", key="Shift"), c)
    assert not c.hands._held_keys


def test_unknown_action_and_bad_coords():
    c, _ = ctx()
    with pytest.raises(ActionError):
        execute_computer_action(call("navigate", url="x"), c)
    with pytest.raises(ActionError):
        execute_computer_action(call("click", x="left", y=3), c)


# ---- logging ------------------------------------------------------------- #


def test_redaction(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "super-secret-value-123")
    assert "super-secret" not in redact("key=super-secret-value-123 and AIzaSyA1234567890abcdefghijklmnopqrstu")
    assert redact("AIzaSyA1234567890abcdefghijklmnopqrstu") == "[REDACTED]"


def test_rotate_by_age_and_size(tmp_path):
    tasks = tmp_path / "tasks"
    old = tasks / "2000-01-01" / "t1"
    new = tasks / "2999-01-01" / "t2"
    for d in (old, new):
        d.mkdir(parents=True)
        (d / "steps.jsonl").write_text("x" * 1000)
    removed = rotate(tasks, keep_days=14, max_total_mb=1)
    assert old.parent in removed and new.exists()


# ---- the loop ------------------------------------------------------------ #


class ScriptedProvider(LLMProvider):
    name = "fake"

    def __init__(self, turns):
        self.turns = list(turns)
        self.received = []
        self.started_with = None

    def start(self, task, screenshot, *, system_prompt, functions):
        self.started_with = (task, screenshot.size, [f.name for f in functions])
        return self.turns.pop(0)

    def send_results(self, results):
        self.received.append(results)
        return self.turns.pop(0)


def deps_for(provider, tmp_path, *, confirm=lambda q, d: True, max_steps=40, on_pause=lambda: "continue"):
    hands, be = make_hands()
    deps = AgentDeps(
        provider=provider, hands=hands, tools=ToolBox(hands), capture=Shot,
        confirm=confirm, on_pause=on_pause, log=TaskLog(tmp_path, "test task"),
        config=BrainConfig(max_steps=max_steps), system_prompt="sys", settle_s=0,
    )
    return deps, be


def turn(*calls, text=""):
    return ModelTurn(calls=list(calls), text=text, usage=Usage(100, 10))


def events(deps):
    return [json.loads(l) for l in deps.log.path.read_text().splitlines()]


def test_full_task_runs_and_logs(tmp_path):
    p = ScriptedProvider([
        turn(ToolCall("1", "click", {"x": 500, "y": 500}, "Click the search box")),
        turn(ToolCall("2", "type", {"text": "weather Tunis", "press_enter": True}, "Type the query")),
        turn(text="It is 15°C in Tunis."),
    ])
    deps, be = deps_for(p, tmp_path)
    final = run_task("search the weather in Tunis", deps)
    assert final["status"] == "done" and final["final_text"] == "It is 15°C in Tunis."
    assert final["step"] == 3 and final["usage"].input_tokens == 300
    assert p.started_with[0] == "search the weather in Tunis"
    assert "get_ui_elements" in p.started_with[2]
    # each batch of results carries the new screenshot
    assert all(r[-1].screenshot is not None for r in p.received)
    kinds = [e["event"] for e in events(deps)]
    assert kinds[0] == "task_started" and kinds[-1] == "task_done"
    assert kinds.count("action") == 2 and kinds.count("model_turn") == 3
    assert (deps.log.dir / "step-001.jpg").exists()


def test_action_errors_are_reported_back_not_fatal(tmp_path):
    p = ScriptedProvider([
        turn(ToolCall("1", "click", {"x": "nope", "y": 1})),
        turn(text="gave up"),
    ])
    deps, _ = deps_for(p, tmp_path)
    final = run_task("t", deps)
    assert final["status"] == "done"
    assert "bad coordinates" in p.received[0][0].error


def test_require_confirmation_declined_halts(tmp_path):
    risky = ToolCall("1", "click", {"x": 1, "y": 1}, "Click Buy now",
                     SafetyDecision("require_confirmation", "purchase"))
    p = ScriptedProvider([turn(risky)])
    asked = []
    deps, be = deps_for(p, tmp_path, confirm=lambda q, d: asked.append(q) or False)
    final = run_task("t", deps)
    assert final["status"] == "denied" and asked and "purchase" in asked[0]
    assert not [e for e in be.events if e[1] == "down"]  # nothing clicked


def test_require_confirmation_approved_sets_acknowledgement(tmp_path):
    risky = ToolCall("1", "click", {"x": 1, "y": 1}, "", SafetyDecision("require_confirmation", "x"))
    p = ScriptedProvider([turn(risky), turn(text="ok")])
    deps, _ = deps_for(p, tmp_path)
    run_task("t", deps)
    assert p.received[0][0].safety_acknowledged is True


def test_blocked_safety_decision_stops(tmp_path):
    p = ScriptedProvider([turn(ToolCall("1", "click", {"x": 1, "y": 1}, "", SafetyDecision("blocked", "injection")))])
    deps, be = deps_for(p, tmp_path)
    assert run_task("t", deps)["status"] == "blocked"
    assert not be.events


def test_shell_needs_approval_and_denial_is_fed_back(tmp_path):
    p = ScriptedProvider([turn(ToolCall("1", "run_shell", {"command": "ls"})), turn(text="done")])
    deps, _ = deps_for(p, tmp_path, confirm=lambda q, d: False)
    final = run_task("t", deps)
    assert final["status"] == "done"
    assert "declined" in p.received[0][0].error
    assert any(e["event"] == "approval" and e["approved"] is False for e in events(deps))


def test_max_steps(tmp_path):
    p = ScriptedProvider([turn(ToolCall(str(i), "wait", {"seconds": 0})) for i in range(10)])
    deps, _ = deps_for(p, tmp_path, max_steps=3)
    final = run_task("t", deps)
    assert final["status"] == "max_steps" and final["step"] == 3


def test_pause_then_stop(tmp_path):
    p = ScriptedProvider([turn(ToolCall("1", "wait", {"seconds": 0})), turn(text="never")])
    deps, _ = deps_for(p, tmp_path, on_pause=lambda: "stop")
    deps.controller.pause()
    final = run_task("t", deps)
    assert final["status"] == "stopped" and final["step"] == 0


def test_pause_then_continue(tmp_path):
    p = ScriptedProvider([turn(text="fine")])
    deps, _ = deps_for(p, tmp_path, on_pause=lambda: "continue")
    deps.controller.pause()
    assert run_task("t", deps)["status"] == "done"


def test_stop_mid_task(tmp_path):
    ctl = Controller()

    class StopAfterFirst(ScriptedProvider):
        def send_results(self, results):
            ctl.stop()
            return super().send_results(results)

    p = StopAfterFirst([turn(ToolCall("1", "wait", {"seconds": 0})),
                        turn(ToolCall("2", "wait", {"seconds": 0})), turn(text="x")])
    deps, _ = deps_for(p, tmp_path)
    deps.controller = ctl
    assert run_task("t", deps)["status"] == "stopped"


def test_api_key_never_logged(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyFAKEFAKEFAKEFAKEFAKEFAKEFAKE12345")
    p = ScriptedProvider([turn(text="key is AIzaSyFAKEFAKEFAKEFAKEFAKEFAKEFAKE12345")])
    deps, _ = deps_for(p, tmp_path)
    run_task("t", deps)
    assert "AIzaSyFAKE" not in deps.log.path.read_text()


def test_stop_while_model_call_hangs(tmp_path):
    import threading, time as _t

    release = threading.Event()

    class Hanging(ScriptedProvider):
        def start(self, *a, **k):
            release.wait(10)  # simulates a stuck HTTP request
            return turn(text="late")

    deps, _ = deps_for(Hanging([]), tmp_path)
    waits = []
    deps.emit = lambda kind, data: waits.append(data["elapsed"]) if kind == "waiting" else None
    threading.Timer(1.3, deps.controller.stop).start()
    t0 = _t.time()
    final = run_task("t", deps)
    release.set()
    assert final["status"] == "stopped"
    assert _t.time() - t0 < 3  # returned promptly, did not wait for the request
    assert waits and waits[0] == 1
    assert any(e["event"] == "stopped_while_waiting" for e in events(deps))


def test_model_error_ends_task_with_error(tmp_path):
    class Broken(ScriptedProvider):
        def start(self, *a, **k):
            raise RuntimeError("400 API key not valid")

    deps, _ = deps_for(Broken([]), tmp_path)
    final = run_task("t", deps)
    assert final["status"] == "error" and "API key not valid" in final["final_text"]


# ---- local model end to end ------------------------------------------------ #


def test_ollama_loop_with_elements_and_safety(tmp_path):
    """Real graph + OllamaProvider (fake HTTP) + element observer + safety policy."""
    from jarvis_agent.accessibility import AppTree, UIElement
    from jarvis_agent.config import SafetyConfig
    from jarvis_agent.llm.ollama import OllamaProvider
    from jarvis_agent.observation import make_observer
    from jarvis_agent.safety import Context, SafetyPolicy
    from test_ollama import FakeOllama, reply

    save = UIElement(id=9, role="AXButton", title="Save", frame=Rect(-1000, 0, 100, 40))
    send = UIElement(id=10, role="AXButton", title="Send", frame=Rect(-800, 0, 100, 40))
    tree = AppTree("Mail", "", 1, [UIElement(id=1, role="AXWindow", frame=REGION, children=[save, send])])
    fake = FakeOllama([
        reply([{"name": "click_element", "element_id": 9}], thought="Save first"),
        reply([{"name": "click_element", "element_id": 10}], thought="Now send"),
        reply([{"name": "shell", "text": "rm -rf ~"}], thought="clean up"),
        reply(done=True, answer="Saved; sending was declined."),
    ])
    provider = OllamaProvider(transport=fake)
    asked = []
    deps, be = deps_for(provider, tmp_path, confirm=lambda q, d: asked.append(q) or False)
    deps.observe_screen = make_observer(deps.tools.state, lambda: "grid", tree_fn=lambda: tree)
    deps.policy = SafetyPolicy(SafetyConfig(), lambda shot: Context(app="Mail", tree=deps.tools.state.get("ax_tree"),
                                                                   frame=shot.frame if shot else None))
    final = run_task("save and send the draft", deps)
    assert final["status"] == "done" and "declined" in final["final_text"]
    chats = fake.chats()
    assert '#9 Button "Save"' in chats[0]["messages"][1]["content"]
    downs = [e for e in be.events if e[:2] == ("mouse", "down")]
    assert len(downs) == 1 and downs[0][2] == -950  # only Save was clicked (centre of its frame)
    assert len(asked) == 1 and "message" in asked[0]  # Send needed a yes, and was declined
    last = chats[3]["messages"][-1]["content"]
    assert "Blocked by the user's safety rules" in last and "dangerous command" in last
    assert "declined" in chats[2]["messages"][-1]["content"]
