"""Gemini Computer Use provider (google-genai Interactions API, desktop environment).

Shapes follow aistudio.google.com/docs/computer-use and google-genai 3.7
(``client.interactions.create``):

- tools: ``{"type": "computer_use", "environment": "desktop",
  "enable_prompt_injection_detection": True}`` plus ``{"type": "function", ...}``
- response: ``interaction.steps`` with ``function_call`` steps (``id``, ``name``,
  ``arguments``; ``intent`` and ``safety_decision`` live inside ``arguments``)
  and ``model_output`` steps (text content)
- results: ``{"type": "function_result", "call_id", "name", "result": [text, image],
  "is_error"}``; an acknowledged confirmation adds ``"safety_acknowledgement": true``
  to the text JSON
- conversation state is kept server-side via ``previous_interaction_id``
"""

from __future__ import annotations

import base64
import io
import json
import logging
import time
from typing import Any

from PIL import Image

from .base import FunctionSpec, LLMProvider, ModelTurn, SafetyDecision, ToolCall, ToolResult, Usage

log = logging.getLogger("jarvis.llm.gemini")

FAILED_STATUSES = {"failed", "cancelled", "incomplete", "budget_exceeded"}
RETRYABLE = ("429", "500", "502", "503", "504", "RESOURCE_EXHAUSTED", "UNAVAILABLE", "timed out", "Timeout")


def encode_image(image: Image.Image, fmt: str = "jpeg", quality: int = 85) -> dict[str, str]:
    """Image content part. JPEG q85 is ~3x smaller than PNG for screenshots (faster uploads)."""
    buf = io.BytesIO()
    if fmt == "png":
        image.save(buf, format="PNG")
        mime = "image/png"
    else:
        image.convert("RGB").save(buf, format="JPEG", quality=quality)
        mime = "image/jpeg"
    return {"type": "image", "data": base64.b64encode(buf.getvalue()).decode("ascii"), "mime_type": mime}


def png_b64(image: Image.Image) -> str:
    return encode_image(image, "png")["data"]


def _get(obj: Any, key: str, default: Any = None) -> Any:
    """Read a field from an SDK model or a plain dict (tests use dicts)."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def parse_interaction(interaction: Any, seen_call_ids: set[str] | None = None) -> ModelTurn:
    seen = seen_call_ids if seen_call_ids is not None else set()
    turn = ModelTurn()
    texts: list[str] = []
    for step in _get(interaction, "steps") or []:
        kind = _get(step, "type")
        if kind == "function_call":
            cid = str(_get(step, "id") or "")
            if cid and cid in seen:
                continue
            seen.add(cid)
            args = dict(_get(step, "arguments") or {})
            sd = args.get("safety_decision")
            safety = None
            if isinstance(sd, dict) and sd.get("decision"):
                safety = SafetyDecision(str(sd["decision"]), str(sd.get("explanation", "")))
            turn.calls.append(ToolCall(cid, str(_get(step, "name")), args, str(args.get("intent", "")), safety))
        elif kind == "model_output":
            err = _get(step, "error")
            if err:
                turn.blocked_reason = str(_get(err, "message") or err)
            for c in _get(step, "content") or []:
                if _get(c, "type") == "text" and _get(c, "text"):
                    texts.append(str(_get(c, "text")))
    turn.text = "\n".join(texts).strip()

    status = str(_get(interaction, "status") or "")
    if status in FAILED_STATUSES and not turn.calls:
        errs = _get(interaction, "errors") or []
        msg = "; ".join(str(_get(e, "message") or e) for e in errs) or f"interaction {status}"
        turn.blocked_reason = turn.blocked_reason or msg

    u = _get(interaction, "usage")
    if u is not None:
        turn.usage = Usage(
            input_tokens=int(_get(u, "total_input_tokens") or 0),
            output_tokens=int(_get(u, "total_output_tokens") or 0),
            thinking_tokens=int(_get(u, "total_thought_tokens") or 0),
        )
    return turn


def result_payload(r: ToolResult, include_image: bool = True, image_format: str = "jpeg") -> dict[str, Any]:
    body: dict[str, Any] = dict(r.output)
    if r.error:
        body["error"] = r.error
    if r.safety_acknowledged:
        body["safety_acknowledgement"] = True
    parts: list[dict[str, Any]] = [{"type": "text", "text": json.dumps(body, ensure_ascii=False, default=str)}]
    if include_image and r.screenshot is not None:
        parts.append(encode_image(r.screenshot, image_format))
    out = {"type": "function_result", "call_id": r.call.id, "name": r.call.name, "result": parts}
    if r.error:
        out["is_error"] = True
    return out


def _short_error(e: Exception) -> str:
    msg = str(e)
    for marker in ("'message': '", '"message": "'):
        if marker in msg:
            return msg.split(marker, 1)[1].split(marker[-1], 1)[0][:160]
    return f"{type(e).__name__}: {msg[:160]}"


def _is_overloaded(e: Exception) -> bool:
    msg = f"{type(e).__name__}: {e}"
    return any(t in msg for t in ("503", "UNAVAILABLE", "service_unavailable", "high demand", "429",
                                  "RESOURCE_EXHAUSTED", "timed out", "Timeout"))


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        thinking_level: str = "",
        temperature: float | None = None,
        prompt_injection_detection: bool = True,
        price_input_per_mtok: float = 0.0,
        price_output_per_mtok: float = 0.0,
        client: Any = None,
        max_retries: int = 2,
        image_format: str = "jpeg",
        request_timeout_s: float = 120.0,
        fallback_models: list[str] | None = None,
        on_notice: Any = None,
    ) -> None:
        if client is None:
            from google import genai
            from google.genai import types

            # Disable the SDK's hidden retries (4 attempts with backoff on 429/5xx):
            # ours are logged, reported to the user and interruptible.
            client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
            )
        self.client = client
        self.model = model
        self.thinking_level = thinking_level
        self.temperature = temperature
        self.prompt_injection_detection = prompt_injection_detection
        self.prices = (price_input_per_mtok, price_output_per_mtok)
        self.max_retries = max_retries
        self.image_format = image_format
        self.request_timeout_s = request_timeout_s
        self._system = ""
        self._tools: list[dict] = []
        self._prev_id: str | None = None
        self._seen: set[str] = set()
        self.fallback_models = [m for m in (fallback_models or []) if m != model]
        self.on_notice = on_notice or (lambda msg: None)

    # ---- request building -------------------------------------------------- #

    def tools_payload(self, functions: list[FunctionSpec]) -> list[dict]:
        cu: dict[str, Any] = {"type": "computer_use", "environment": "desktop"}
        if self.prompt_injection_detection:
            cu["enable_prompt_injection_detection"] = True
        fns = [
            {"type": "function", "name": f.name, "description": f.description, "parameters": f.parameters}
            for f in functions
        ]
        return [cu, *fns]

    def _request(self, input_: list[dict]) -> Any:
        kw: dict[str, Any] = {"model": self.model, "input": input_, "tools": self._tools}
        if self._system:
            kw["system_instruction"] = self._system
        if self._prev_id:
            kw["previous_interaction_id"] = self._prev_id
        gen: dict[str, Any] = {}
        if self.thinking_level:
            gen["thinking_level"] = self.thinking_level
        if self.temperature is not None:
            gen["temperature"] = self.temperature
        if gen:
            kw["generation_config"] = gen
        delay = 2.0
        for attempt in range(self.max_retries + 1):
            try:
                return self.client.interactions.create(**kw, timeout=self.request_timeout_s)
            except Exception as e:  # SDK error classes vary; retry only transient ones
                msg = f"{type(e).__name__}: {e}"
                hopeless = "limit: 0" in msg  # quota is zero on this tier: retrying never helps
                if attempt >= self.max_retries or hopeless or not any(t in msg for t in RETRYABLE):
                    raise
                log.warning("Gemini call failed (%s), retrying in %.0fs", msg[:200], delay)
                self.on_notice(f"{self.model}: {_short_error(e)} — retrying in {delay:.0f}s")
                time.sleep(delay)
                delay *= 2

    def _turn(self, input_: list[dict]) -> ModelTurn:
        interaction = self._request(input_)
        self._prev_id = _get(interaction, "id") or self._prev_id
        return parse_interaction(interaction, self._seen)

    # ---- LLMProvider ------------------------------------------------------- #

    def start(self, task: str, screenshot: Image.Image, *, system_prompt: str,
              functions: list[FunctionSpec], observation: str = "") -> ModelTurn:
        self._system = system_prompt
        self._tools = self.tools_payload(functions)
        self._prev_id = None
        self._seen = set()
        first = [{"type": "text", "text": f"Task from the user: {task}"}, encode_image(screenshot, self.image_format)]
        # An overloaded model is only swapped before the conversation starts:
        # server-side history (previous_interaction_id) belongs to one model.
        candidates = [self.model, *self.fallback_models]
        for i, model in enumerate(candidates):
            self.model = model
            try:
                return self._turn(first)
            except Exception as e:
                if i == len(candidates) - 1 or not _is_overloaded(e):
                    raise
                nxt = candidates[i + 1]
                log.warning("%s unavailable (%s); falling back to %s", model, _short_error(e), nxt)
                self.on_notice(f"{model} is overloaded — switching to {nxt}")
        raise AssertionError("unreachable")

    def send_results(self, results: list[ToolResult]) -> ModelTurn:
        # The screen after the whole batch is attached to the last result only.
        payload = [result_payload(r, include_image=(i == len(results) - 1), image_format=self.image_format)
                   for i, r in enumerate(results)]
        return self._turn(payload)

    def ping(self) -> tuple[str, Usage]:
        """Tiny text-only request to check key, model name and latency."""
        kw: dict[str, Any] = {"model": self.model, "input": "Reply with exactly: OK"}
        if self.thinking_level:
            kw["generation_config"] = {"thinking_level": "low"}
        interaction = self.client.interactions.create(**kw, timeout=self.request_timeout_s)
        turn = parse_interaction(interaction)
        if turn.blocked_reason:
            raise RuntimeError(turn.blocked_reason)
        return turn.text, turn.usage

    def estimate_cost_usd(self, usage: Usage) -> float:
        pin, pout = self.prices
        return (usage.input_tokens * pin + (usage.output_tokens + usage.thinking_tokens) * pout) / 1_000_000
