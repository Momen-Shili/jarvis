"""Ollama provider: request shape, JSON parsing/repair, action conversion, history trimming."""

import json

import pytest
from PIL import Image

from jarvis_agent.llm.base import ToolCall, ToolResult
from jarvis_agent.llm.ollama import (
    OllamaError,
    OllamaProvider,
    actions_to_calls,
    coord_mode_for,
    parse_json_reply,
)


def img(w=640, h=400):
    return Image.new("RGB", (w, h), (20, 30, 40))


class FakeOllama:
    def __init__(self, replies, caps=("completion", "vision"), models=("qwen3-vl:4b",)):
        self.replies = list(replies)
        self.caps = list(caps)
        self.models = list(models)
        self.requests = []

    def __call__(self, method, path, body, timeout):
        self.requests.append((method, path, body))
        if path == "/api/tags":
            return {"models": [{"name": m} for m in self.models]}
        if path == "/api/show":
            return {"capabilities": self.caps}
        if path == "/api/chat":
            r = self.replies.pop(0)
            if isinstance(r, Exception):
                raise r
            content = r if isinstance(r, str) else json.dumps(r)
            return {"message": {"role": "assistant", "content": content},
                    "prompt_eval_count": 900, "eval_count": 40}
        raise AssertionError(path)

    def chats(self):
        return [b for m, p, b in self.requests if p == "/api/chat"]


def reply(actions=(), done=False, answer="", thought="ok"):
    return {"thought": thought, "actions": list(actions), "done": done, "answer": answer}


def test_coord_modes():
    assert coord_mode_for("qwen2.5vl:7b") == "pixels"
    assert coord_mode_for("qwen3-vl:4b") == "grid"
    assert coord_mode_for("gemma3:4b") == "grid"
    assert coord_mode_for("qwen2.5vl:7b", "grid") == "grid"


def test_parse_json_reply_tolerates_fences_and_noise():
    assert parse_json_reply('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_reply('Sure! {"a": 2} hope this helps') == {"a": 2}
    with pytest.raises(ValueError):
        parse_json_reply("no json here")


def test_actions_to_calls_grid_and_pixels():
    acts = [
        {"name": "click_element", "element_id": 12},
        {"name": "click", "x": 500, "y": 1000},
        {"name": "type", "text": "hello", "enter": True},
        {"name": "key", "key": "ctrl+l"},
        {"name": "scroll", "direction": "down"},
        {"name": "open_app", "text": "Notepad"},
        {"name": "open_url", "text": "example.com"},
        {"name": "wait", "seconds": 2},
        {"name": "shell", "text": "dir"},
        {"name": "fly"},
        {"name": "type"},
    ]
    conv = actions_to_calls(acts, step=3, coord_mode="grid", image_size=(1280, 800))
    names = [c.name for c in conv.calls]
    assert names == ["click_element", "click", "type", "press_key", "scroll", "open_app", "open_url",
                     "wait", "run_shell"]
    assert conv.calls[1].args == {"x": 500.0, "y": 999}  # clamped to the 0-999 executor grid
    assert conv.calls[2].args == {"text": "hello", "press_enter": True}
    assert conv.calls[0].id == "s3-a0"
    assert len(conv.problems) == 2
    px = actions_to_calls([{"name": "click", "x": 640, "y": 200}], step=1, coord_mode="pixels",
                          image_size=(1280, 800))
    assert px.calls[0].args == {"x": 500.0, "y": 250.0}


def test_click_with_only_element_id_becomes_click_element():
    conv = actions_to_calls([{"name": "double_click", "element_id": 4}], step=1, coord_mode="grid", image_size=(10, 10))
    assert conv.calls[0].name == "click_element" and conv.calls[0].args["action"] == "double_click"


def test_start_request_shape_and_turn():
    fake = FakeOllama([reply([{"name": "open_app", "text": "Notepad"}], thought="Open Notepad")],
                      caps=["completion", "vision", "thinking"])
    p = OllamaProvider(model="qwen3-vl:4b", transport=fake, num_ctx=8192)
    turn = p.start("write a poem", img(), system_prompt="SYS", functions=[], observation="#1 Button \"OK\"")
    assert turn.calls[0].name == "open_app" and turn.calls[0].intent == "Open Notepad"
    assert turn.usage.input_tokens == 900 and turn.usage.output_tokens == 40
    body = fake.chats()[0]
    assert body["model"] == "qwen3-vl:4b" and body["stream"] is False
    assert body["think"] is False and body["options"]["num_ctx"] == 8192
    assert body["format"]["required"] == ["thought", "actions", "done", "answer"]
    assert body["messages"][0] == {"role": "system", "content": "SYS"}
    user = body["messages"][1]
    assert "write a poem" in user["content"] and '#1 Button "OK"' in user["content"]
    assert len(user["images"]) == 1


def test_no_think_param_without_thinking_capability():
    fake = FakeOllama([reply(done=True, answer="hi")])
    p = OllamaProvider(transport=fake)
    t = p.start("t", img(), system_prompt="", functions=[])
    assert t.done and t.text == "hi"
    assert "think" not in fake.chats()[0]


def test_repairs_invalid_json_then_gives_up():
    fake = FakeOllama(["not json", reply([{"name": "wait"}])])
    p = OllamaProvider(transport=fake)
    t = p.start("t", img(), system_prompt="", functions=[])
    assert t.calls[0].name == "wait"
    retry = fake.chats()[1]["messages"]
    assert retry[-1]["role"] == "user" and "valid JSON" in retry[-1]["content"]

    fake2 = FakeOllama(["x", "y", "z"])
    p2 = OllamaProvider(transport=fake2, max_repairs=2)
    t2 = p2.start("t", img(), system_prompt="", functions=[])
    assert t2.done and "unusable" in t2.blocked_reason


def test_empty_actions_not_done_is_repaired():
    fake = FakeOllama([reply([]), reply(done=True, answer="finished")])
    t = OllamaProvider(transport=fake).start("t", img(), system_prompt="", functions=[])
    assert t.done and t.text == "finished"


def test_history_keeps_only_latest_image_and_trims():
    replies = [reply([{"name": "wait"}]) for _ in range(8)] + [reply(done=True, answer="ok")]
    fake = FakeOllama(replies)
    p = OllamaProvider(transport=fake, history_turns=2)
    turn = p.start("task X", img(), system_prompt="S", functions=[], observation="obs0")
    for i in range(8):
        res = [ToolResult(turn.calls[0], output={"waited_s": 1}, screenshot=img(), observation=f"obs{i + 1}")]
        turn = p.send_results(res)
    assert turn.done
    msgs = fake.chats()[-1]["messages"]
    # system + first task message + 2 exchanges (assistant,user)*2
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user", "assistant", "user"]
    assert sum(1 for m in msgs if "images" in m) == 1 and "images" in msgs[-1]
    assert "obs8" in msgs[-1]["content"] and "task X" in msgs[-1]["content"]
    assert "obs7" not in msgs[3]["content"]  # older observations are dropped


def test_repeat_warning_and_error_summary():
    replies = [reply([{"name": "click", "x": 10, "y": 10}]) for _ in range(4)]
    fake = FakeOllama(replies)
    p = OllamaProvider(transport=fake)
    t = p.start("t", img(), system_prompt="", functions=[])
    for _ in range(3):
        t = p.send_results([ToolResult(t.calls[0], error="ValueError: nope", screenshot=img())])
    last = fake.chats()[-1]["messages"][-1]["content"]
    assert "FAILED: ValueError: nope" in last and "repeated the same action 3 times" in last


def test_check_reports_missing_and_non_vision_models():
    p = OllamaProvider(model="qwen3-vl:8b", transport=FakeOllama([], models=["qwen2.5:latest"]))
    with pytest.raises(OllamaError, match="ollama pull qwen3-vl:8b"):
        p.check()
    p = OllamaProvider(model="qwen2.5", transport=FakeOllama([], caps=["completion"], models=["qwen2.5:latest"]))
    with pytest.raises(OllamaError, match="no vision"):
        p.check()


def test_http_error_when_server_down():
    p = OllamaProvider(host="http://127.0.0.1:9")  # discard port: nothing listens
    with pytest.raises(OllamaError, match="Is it running"):
        p.installed_models()
