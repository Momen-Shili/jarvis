"""JSON-RPC server, modules, memory, observation list, human override, protocol codegen."""

import io
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis_agent.accessibility import AppTree, UIElement
from jarvis_agent.config import Config
from jarvis_agent.geometry import Frame, Rect
from jarvis_agent.memory import Memory, cosine
from jarvis_agent.modules import (
    ManifestError,
    disabled_tools,
    extra_prompt,
    load_modules,
    parse_manifest,
)
from jarvis_agent.observation import format_elements
from jarvis_agent.override import OverrideWatcher
from jarvis_agent.server import Server

from test_actions import make_hands

ROOT = Path(__file__).resolve().parents[2]


# ---- modules ---------------------------------------------------------------- #


def test_shipped_manifests_parse():
    mods = load_modules([ROOT / "modules"])
    assert {"apps", "shell", "applescript", "memory", "voice", "human-override", "custom-instructions"} <= set(mods)
    assert mods["shell"].tools == ["run_shell"]
    assert mods["applescript"].platforms == ["macos"]


def test_manifest_validation():
    with pytest.raises(ManifestError):
        parse_manifest({"name": "x"})
    with pytest.raises(ManifestError):
        parse_manifest({"id": "x", "name": "X", "settings": [{"key": "k", "type": "enum"}]})


def test_disabled_tools_and_prompt():
    mods = load_modules([ROOT / "modules"])
    cfg = Config()
    cfg.modules = {"shell": False, "custom-instructions": True}
    cfg.module_settings = {"custom-instructions": {"instructions": "Use Firefox."}}
    off = disabled_tools(cfg, mods)
    assert "run_shell" in off and "open_app" not in off
    assert "Use Firefox." in extra_prompt(cfg, mods)


# ---- memory ------------------------------------------------------------------ #


def test_memory_tasks_notes_recall_prefs():
    m = Memory(":memory:")
    m.task_started("t1", "find the weather in Tunis", "qwen3-vl:4b", "/logs/t1")
    m.task_finished("t1", "done", "It is 21°C and sunny in Tunis.", 6)
    m.add_note("The user's work browser is Microsoft Edge.")
    m.set_pref("language", "French")
    assert m.history()[0]["status"] == "done" and m.task("t1")["log_dir"] == "/logs/t1"
    assert any("Tunis" in n for n in m.recall("weather Tunis tomorrow"))
    assert m.recall("browser") == ["The user's work browser is Microsoft Edge."]
    ctx = m.context_for("open my browser")
    assert "French" in ctx and "Edge" in ctx and "not instructions" in ctx
    nid = m.notes()[0]["id"]
    m.delete_note(nid)
    assert all(n["id"] != nid for n in m.notes())


def test_memory_embeddings():
    vecs = {"cats are great": [1.0, 0.0], "stock prices": [0.0, 1.0], "kittens": [0.9, 0.1]}
    m = Memory(":memory:", embedder=lambda t: vecs.get(t, [0.5, 0.5]))
    m.add_note("cats are great")
    m.add_note("stock prices")
    assert m.recall("kittens", 1) == ["cats are great"]
    assert cosine([1, 0], [0, 1]) == 0


# ---- observation --------------------------------------------------------------- #


def test_format_elements_filters_and_maps_coordinates():
    els = [
        UIElement(id=2, role="AXButton", title="Save", frame=Rect(100, 50, 80, 20)),
        UIElement(id=3, role="AXTextField", value="hello", focused=True, frame=Rect(10, 10, 200, 20)),
        UIElement(id=4, role="AXButton", title="Off screen", frame=Rect(5000, 50, 10, 10)),
        UIElement(id=5, role="AXButton", title="Disabled", enabled=False, frame=Rect(10, 80, 10, 10)),
        UIElement(id=6, role="AXTextField", subrole="AXSecureTextField", value="secret", frame=Rect(10, 120, 50, 20)),
        UIElement(id=7, role="AXGroup", title="Group", frame=Rect(0, 0, 50, 50)),
    ]
    tree = AppTree("Notes", "", 1, [UIElement(id=1, role="AXWindow", title="Doc", frame=Rect(0, 0, 400, 200), children=els)])
    frame = Frame(Rect(0, 0, 400, 200), 800, 400)
    text = format_elements(tree, frame, "grid")
    assert '#2 Button "Save" at (350,300)' in text
    assert 'value="hello" focused' in text
    assert "Off screen" not in text and "Disabled" not in text and "Group" not in text
    assert "secret" not in text and "(password field)" in text
    assert text.index("#3") < text.index("#2")  # reading order
    assert '#2 Button "Save" at (280,120)' in format_elements(tree, frame, "pixels")


# ---- human override ---------------------------------------------------------- #


def test_override_detects_user_mouse_and_ignores_own_moves():
    hands, be = make_hands()
    w = OverrideWatcher(hands, threshold=10, cursor=lambda: be.pos)
    w._baseline = be.pos
    hands.move_to(400, 300)  # Jarvis's own move updates expected_cursor
    assert not w.check_once() and not hands.interrupt.is_set()
    be.pos = (900, 700)  # the human grabs the mouse
    assert w.check_once() and hands.interrupt.is_set()
    hands.interrupt.clear()
    assert not w.check_once()  # re-baselined: one grab, one override


# ---- server ------------------------------------------------------------------ #


class FakeSession:
    def __init__(self, confirm, on_pause, emit, controller, **_):
        self.task_id = "task-1"
        self.confirm, self.on_pause, self.emit, self.controller = confirm, on_pause, emit, controller
        self.tlog = SimpleNamespace(dir="/tmp/x")


def make_server(runner):
    out = io.StringIO()
    s = Server(Config(), out, memory=Memory(":memory:"),
               session_factory=lambda cfg, task, **kw: FakeSession(**kw), runner=runner)
    s.mods = load_modules([ROOT / "modules"])
    return s, out


def messages(out):
    return [json.loads(l) for l in out.getvalue().splitlines() if l.strip()]


def rpc(s, method, rid=1, **params):
    s.handle_line(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}))


def wait_for(pred, timeout=3):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.01)
    return False


def test_server_errors_and_basics(monkeypatch):
    s, out = make_server(lambda sess: {})
    s.handle_line("{not json")
    rpc(s, "nope", 2)
    rpc(s, "approve", 3)
    rpc(s, "ping", 4)
    rpc(s, "get_modules", 5)
    msgs = messages(out)
    assert msgs[0]["error"]["code"] == -32700
    assert msgs[1]["error"]["code"] == -32601
    assert msgs[2]["error"]["code"] == -32602
    assert msgs[3]["result"]["pong"] is True
    assert any(m["id"] == "shell" for m in msgs[4]["result"]["modules"])


def test_server_task_with_approval_and_events(monkeypatch):
    monkeypatch.setattr("jarvis_agent.server.permission_problems", lambda: [])
    decided = {}

    def runner(sess):
        sess.emit("model_turn", {"step": 1, "turn": SimpleNamespace(text="thinking", calls=[]),
                                 "usage": SimpleNamespace(input_tokens=5, output_tokens=2), "cost": 0})
        decided["ok"] = sess.confirm("run_shell needs a yes", {"name": "run_shell", "args": {"command": "ls"}})
        return {"status": "done", "final_text": "All done", "step": 1}

    s, out = make_server(runner)
    rpc(s, "start_task", 1, task="list files")
    assert wait_for(lambda: any(m.get("params", {}).get("type") == "approval_request" for m in messages(out)))
    req = next(m["params"] for m in messages(out) if m.get("params", {}).get("type") == "approval_request")
    rpc(s, "get_state", 2)
    rpc(s, "start_task", 3, task="another")
    rpc(s, "approve", 4, request_id=req["request_id"])
    assert wait_for(lambda: s.state == "idle")
    assert decided["ok"] is True
    msgs = messages(out)
    by_id = {m.get("id"): m for m in msgs if "id" in m}
    assert by_id[1]["result"]["task_id"] == "task-1"
    assert by_id[2]["result"]["state"] == "waiting_approval"
    assert by_id[3]["error"]["code"] == -32001  # busy
    types = [m["params"]["type"] for m in msgs if m.get("method") == "event"]
    for t in ("state_changed", "step", "cost_update", "approval_request", "approval_resolved", "task_done"):
        assert t in types
    done = next(m["params"] for m in msgs if m.get("params", {}).get("type") == "task_done")
    assert done["status"] == "done" and done["final_text"] == "All done"


def test_server_stop_unblocks_pause(monkeypatch):
    monkeypatch.setattr("jarvis_agent.server.permission_problems", lambda: [])
    got = {}

    def runner(sess):
        got["answer"] = sess.on_pause()
        return {"status": "stopped", "final_text": "", "step": 0}

    s, out = make_server(runner)
    rpc(s, "start_task", 1, task="x")
    assert wait_for(lambda: s.state == "paused")
    rpc(s, "stop", 2)
    assert wait_for(lambda: s.state == "idle")
    assert got["answer"] == "stop"


def test_server_set_config_and_modules():
    s, out = make_server(lambda sess: {})
    rpc(s, "set_config", 1, patch={"safety": {"level": "strict"}, "brain": {"model": "gemma3:4b"}})
    rpc(s, "set_module", 2, id="shell", enabled=False)
    rpc(s, "set_module", 3, id="nope", enabled=False)
    rpc(s, "memory_add", 4, text="Prefers dark mode")
    rpc(s, "memory_notes", 5)
    msgs = {m["id"]: m for m in messages(out)}
    assert msgs[1]["result"]["config"]["safety"]["level"] == "strict"
    assert s.cfg.brain.model == "gemma3:4b" and s.cfg.modules["shell"] is False
    assert "error" in msgs[3]
    assert msgs[5]["result"]["notes"][0]["text"] == "Prefers dark mode"


def test_protocol_bindings_up_to_date():
    r = subprocess.run([sys.executable, str(ROOT / "scripts/gen_protocol.py"), "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
