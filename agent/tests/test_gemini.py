"""Gemini provider: request payloads and response parsing, against the real SDK types."""

import base64
import io
import json

from PIL import Image

from jarvis_agent.llm.base import FunctionSpec, ToolCall, ToolResult
from jarvis_agent.llm.gemini import GeminiProvider, parse_interaction, result_payload
from jarvis_agent.tools import ToolBox


class FakeInteractions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def create(self, **kw):
        self.requests.append(kw)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class FakeClient:
    def __init__(self, responses):
        self.interactions = FakeInteractions(responses)


def img():
    return Image.new("RGB", (64, 40), (10, 20, 30))


def interaction(id, steps, status="requires_action", usage=None):
    return {"id": id, "status": status, "steps": steps,
            "usage": usage or {"total_input_tokens": 1000, "total_output_tokens": 50, "total_thought_tokens": 20}}


def fc(id, name, **arguments):
    return {"type": "function_call", "id": id, "name": name, "arguments": arguments}


def test_sdk_accepts_our_tool_and_result_shapes():
    """Validate our dicts against the SDK's own pydantic models."""
    from google.genai._gaos.types.interactions.computeruse import ComputerUse
    from google.genai._gaos.types.interactions.functionresultstep import FunctionResultStep

    p = GeminiProvider(model="m", client=FakeClient([]))
    tools = p.tools_payload([FunctionSpec("f", "d", {"type": "object", "properties": {}})])
    cu = ComputerUse.model_validate(tools[0])
    assert cu.environment == "desktop" and cu.enable_prompt_injection_detection is True
    assert tools[1] == {"type": "function", "name": "f", "description": "d",
                        "parameters": {"type": "object", "properties": {}}}

    r = ToolResult(ToolCall("call-1", "click", {"x": 1, "y": 2}), output={"ok": 1}, screenshot=img(),
                   safety_acknowledged=True)
    payload = result_payload(r)
    step = FunctionResultStep.model_validate(payload)
    assert step.call_id == "call-1" and step.name == "click"
    text = json.loads(payload["result"][0]["text"])
    assert text == {"ok": 1, "safety_acknowledgement": True}
    assert payload["result"][1]["mime_type"] == "image/jpeg"
    Image.open(io.BytesIO(base64.b64decode(payload["result"][1]["data"])))


def test_sdk_parses_function_call_steps():
    from google.genai._gaos.types.interactions.functioncallstep import FunctionCallStep

    step = FunctionCallStep.model_validate(fc("a1", "click", x=450, y=120, intent="Click search"))
    turn = parse_interaction({"id": "i", "status": "requires_action", "steps": [step]})
    assert turn.calls[0].name == "click" and turn.calls[0].intent == "Click search"


def test_parse_safety_decision_text_and_usage():
    turn = parse_interaction(interaction("i1", [
        {"type": "model_output", "content": [{"type": "text", "text": "I'll tick the box."}]},
        fc("c1", "click", x=60, y=100, intent="tick",
           safety_decision={"explanation": "Must check check-box", "decision": "require_confirmation"}),
    ]))
    c = turn.calls[0]
    assert c.safety.needs_confirmation and c.safety.explanation == "Must check check-box"
    assert turn.text == "I'll tick the box." and not turn.done
    assert (turn.usage.input_tokens, turn.usage.output_tokens, turn.usage.thinking_tokens) == (1000, 50, 20)


def test_final_answer_and_failed_status():
    done = parse_interaction(interaction("i", [{"type": "model_output", "content": [{"type": "text", "text": "Done."}]}],
                                         status="completed"))
    assert done.done and done.text == "Done." and not done.blocked_reason
    failed = parse_interaction({"id": "i", "status": "failed", "steps": [],
                                "errors": [{"message": "prompt injection detected"}]})
    assert failed.blocked_reason == "prompt injection detected"


def test_conversation_flow_and_request_fields():
    client = FakeClient([
        interaction("int-1", [fc("c1", "click", x=1, y=2), fc("c2", "type", text="hi")]),
        interaction("int-2", [{"type": "model_output", "content": [{"type": "text", "text": "ok"}]}],
                    status="completed"),
    ])
    p = GeminiProvider(model="gemini-4-hydrogen", client=client, thinking_level="low")
    hands = None
    t1 = p.start("do it", img(), system_prompt="SYS", functions=ToolBox(hands).specs)
    assert [c.name for c in t1.calls] == ["click", "type"]
    req1 = client.interactions.requests[0]
    assert req1["model"] == "gemini-4-hydrogen" and req1["system_instruction"] == "SYS"
    assert req1["generation_config"] == {"thinking_level": "low"}
    assert "previous_interaction_id" not in req1
    assert req1["timeout"] == 120.0
    assert req1["input"][1]["mime_type"] == "image/jpeg"
    assert req1["input"][0]["text"] == "Task from the user: do it" and req1["input"][1]["type"] == "image"
    names = [t.get("name") for t in req1["tools"]]
    assert names == [None, "get_ui_elements", "click_element", "open_app", "open_url", "run_applescript", "run_shell"]

    results = [ToolResult(t1.calls[0], screenshot=img()), ToolResult(t1.calls[1], error="boom", screenshot=img())]
    t2 = p.send_results(results)
    assert t2.done and t2.text == "ok"
    req2 = client.interactions.requests[1]
    assert req2["previous_interaction_id"] == "int-1"
    assert [len(r["result"]) for r in req2["input"]] == [1, 2]  # image only on the last result
    assert req2["input"][1]["is_error"] is True and "boom" in req2["input"][1]["result"][0]["text"]


def test_retries_transient_errors(monkeypatch):
    monkeypatch.setattr("jarvis_agent.llm.gemini.time.sleep", lambda s: None)
    client = FakeClient([RuntimeError("503 UNAVAILABLE"), interaction("i", [], status="completed")])
    p = GeminiProvider(model="m", client=client)
    assert p.start("t", img(), system_prompt="", functions=[]).done
    assert len(client.interactions.requests) == 2


def test_does_not_retry_auth_errors():
    client = FakeClient([RuntimeError("400 API key not valid")])
    p = GeminiProvider(model="m", client=client)
    try:
        p.start("t", img(), system_prompt="", functions=[])
    except RuntimeError as e:
        assert "API key" in str(e)
    else:
        raise AssertionError


def test_cost_estimate():
    from jarvis_agent.llm.base import Usage

    p = GeminiProvider(model="m", client=FakeClient([]), price_input_per_mtok=1.0, price_output_per_mtok=4.0)
    assert p.estimate_cost_usd(Usage(1_000_000, 100_000, 150_000)) == 2.0


def test_png_option_and_ping():
    client = FakeClient([interaction("p", [{"type": "model_output", "content": [{"type": "text", "text": "OK"}]}],
                                     status="completed")])
    p = GeminiProvider(model="m", client=client, image_format="png", thinking_level="low")
    assert result_payload(ToolResult(ToolCall("c", "click", {}), screenshot=img()),
                          image_format="png")["result"][1]["mime_type"] == "image/png"
    text, usage = p.ping()
    assert text == "OK" and usage.input_tokens == 1000
    assert client.interactions.requests[0]["input"] == "Reply with exactly: OK"


def test_falls_back_when_model_overloaded_at_start(monkeypatch):
    monkeypatch.setattr("jarvis_agent.llm.gemini.time.sleep", lambda s: None)
    busy = RuntimeError("Error code: 503 - {'error': {'message': 'gemini-4-hydrogen is currently experiencing high demand'}}")
    client = FakeClient([busy, busy, interaction("i", [], status="completed")])
    notices = []
    p = GeminiProvider(model="gemini-4-hydrogen", client=client, max_retries=1,
                       fallback_models=["gemini-4-neon"], on_notice=notices.append)
    assert p.start("t", img(), system_prompt="", functions=[]).done
    assert [r["model"] for r in client.interactions.requests] == ["gemini-4-hydrogen"] * 2 + ["gemini-4-neon"]
    assert p.model == "gemini-4-neon"
    assert any("switching to gemini-4-neon" in n for n in notices)
    assert any("high demand" in n for n in notices)


def test_no_fallback_for_non_overload_errors():
    client = FakeClient([RuntimeError("400 invalid argument")])
    p = GeminiProvider(model="a", client=client, fallback_models=["b"])
    try:
        p.start("t", img(), system_prompt="", functions=[])
    except RuntimeError:
        pass
    assert len(client.interactions.requests) == 1
