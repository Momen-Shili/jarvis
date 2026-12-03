"""Local vision model through Ollama's REST API (``/api/chat``).

Small local models are unreliable at native tool calling and at exact pixel
grounding, so this provider:

- asks for ONE JSON object per step, enforced with Ollama structured outputs
  (``format`` = JSON schema), and converts its actions to ``ToolCall``s;
- sends a numbered list of on-screen UI elements with every screenshot
  (``wants_observation``) so the model can answer ``click_element #12``;
- keeps only the latest screenshot in the history (older turns are text only)
  to fit a small context window;
- picks the coordinate convention per model family: Qwen2.5-VL was trained on
  absolute pixels, Qwen3-VL and most others on a 0-1000 relative grid.

API reference: https://docs.ollama.com/api/chat (stream=false, images as
base64, ``format``, ``options.num_ctx``, ``keep_alive``, ``think``).
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

from PIL import Image

from .base import FunctionSpec, LLMProvider, ModelTurn, ToolCall, ToolResult, Usage

log = logging.getLogger("jarvis.ollama")

DEFAULT_HOST = "http://127.0.0.1:11434"
GRID = 1000

ACTION_NAMES = [
    "click_element", "click", "double_click", "right_click", "type", "key", "scroll",
    "open_app", "open_url", "wait", "shell",
]

RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "thought": {"type": "string"},
        "actions": {
            "type": "array",
            "maxItems": 3,
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "enum": ACTION_NAMES},
                    "element_id": {"type": "integer"},
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "text": {"type": "string"},
                    "key": {"type": "string"},
                    "enter": {"type": "boolean"},
                    "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                    "seconds": {"type": "number"},
                },
                "required": ["name"],
            },
        },
        "done": {"type": "boolean"},
        "answer": {"type": "string"},
    },
    "required": ["thought", "actions", "done", "answer"],
}


class OllamaError(RuntimeError):
    pass


def coord_mode_for(model: str, configured: str = "auto") -> str:
    """'pixels' (absolute image pixels) or 'grid' (0-1000 relative)."""
    if configured in ("pixels", "grid"):
        return configured
    m = model.lower().replace("_", "").replace("-", "")
    if "qwen2.5vl" in m or "qwen25vl" in m:
        return "pixels"
    return "grid"


def encode_image(img: Image.Image, fmt: str = "jpeg") -> str:
    buf = io.BytesIO()
    if fmt == "png":
        img.save(buf, format="PNG")
    else:
        img.convert("RGB").save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("ascii")


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_json_reply(content: str) -> dict[str, Any]:
    """Parse the model's JSON, tolerating code fences and text around the object."""
    s = _FENCE.sub("", content.strip())
    try:
        v = json.loads(s)
    except json.JSONDecodeError:
        a, b = s.find("{"), s.rfind("}")
        if a < 0 or b <= a:
            raise
        v = json.loads(s[a:b + 1])
    if not isinstance(v, dict):
        raise ValueError("reply is not a JSON object")
    return v


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


@dataclass
class Converted:
    calls: list[ToolCall]
    problems: list[str]


def actions_to_calls(actions: list[Any], *, step: int, coord_mode: str,
                     image_size: tuple[int, int]) -> Converted:
    """Model JSON actions -> ToolCalls understood by the executor / ToolBox."""
    calls: list[ToolCall] = []
    problems: list[str] = []
    iw, ih = image_size

    def grid_xy(a: dict) -> tuple[float, float] | None:
        x, y = _num(a.get("x")), _num(a.get("y"))
        if x is None or y is None:
            return None
        if coord_mode == "pixels" and iw and ih:
            x, y = x * GRID / iw, y * GRID / ih
        return (min(max(x, 0), GRID - 1), min(max(y, 0), GRID - 1))

    for i, a in enumerate(actions or []):
        cid = f"s{step}-a{i}"
        if not isinstance(a, dict):
            problems.append(f"action {i + 1} is not an object")
            continue
        name = str(a.get("name", "")).strip().lower()
        text = a.get("text")
        text = "" if text is None else str(text)
        intent = str(a.get("intent", "") or "")
        if name == "click_element":
            eid = a.get("element_id")
            if eid is None:
                problems.append("click_element needs element_id")
                continue
            calls.append(ToolCall(cid, "click_element", {"element_id": int(eid), "action": "click"}, intent))
        elif name in ("click", "double_click", "right_click"):
            if a.get("element_id") is not None and a.get("x") is None:
                action = {"click": "click", "double_click": "double_click", "right_click": "right_click"}[name]
                calls.append(ToolCall(cid, "click_element", {"element_id": int(a["element_id"]), "action": action}, intent))
                continue
            xy = grid_xy(a)
            if xy is None:
                problems.append(f"{name} needs x and y (or element_id)")
                continue
            calls.append(ToolCall(cid, name, {"x": xy[0], "y": xy[1]}, intent))
        elif name == "type":
            if not text:
                problems.append("type needs text")
                continue
            calls.append(ToolCall(cid, "type", {"text": text, "press_enter": bool(a.get("enter"))}, intent))
        elif name == "key":
            key = str(a.get("key") or text).strip()
            if not key:
                problems.append("key needs key")
                continue
            calls.append(ToolCall(cid, "press_key", {"key": key}, intent))
        elif name == "scroll":
            args: dict[str, Any] = {"direction": str(a.get("direction") or "down"), "magnitude_in_pixels": 400}
            xy = grid_xy(a)
            if xy is not None:
                args.update(x=xy[0], y=xy[1])
            calls.append(ToolCall(cid, "scroll", args, intent))
        elif name == "open_app":
            app = text or str(a.get("app", ""))
            if not app:
                problems.append("open_app needs text (the app name)")
                continue
            calls.append(ToolCall(cid, "open_app", {"app": app}, intent))
        elif name == "open_url":
            url = text or str(a.get("url", ""))
            if not url:
                problems.append("open_url needs text (the URL)")
                continue
            calls.append(ToolCall(cid, "open_url", {"url": url}, intent))
        elif name == "wait":
            calls.append(ToolCall(cid, "wait", {"seconds": _num(a.get("seconds")) or 1.0}, intent))
        elif name == "shell":
            cmd = text or str(a.get("command", ""))
            if not cmd:
                problems.append("shell needs text (the command)")
                continue
            calls.append(ToolCall(cid, "run_shell", {"command": cmd}, intent))
        else:
            problems.append(f"unknown action {name!r}")
    return Converted(calls, problems)


def _signature(c: ToolCall) -> str:
    return c.name + json.dumps(c.args, sort_keys=True, default=str)


def summarize_result(i: int, r: ToolResult) -> str:
    c = r.call
    args = {k: v for k, v in c.args.items() if not k.startswith("_")}
    if c.name in ("click", "double_click", "right_click", "scroll"):
        args = {k: (round(v) if isinstance(v, float) else v) for k, v in args.items()}
    if c.name == "type":
        args = {"text": str(args.get("text", ""))[:60], "enter": args.get("press_enter", False)}
    head = f"{i}. {c.name} {json.dumps(args, ensure_ascii=False)}"
    if r.error:
        return f"{head} -> FAILED: {r.error}"
    out = {k: v for k, v in (r.output or {}).items() if k not in ("elements",)}
    out_txt = json.dumps(out, ensure_ascii=False, default=str)[:300] if out else "ok"
    return f"{head} -> {out_txt}"


class OllamaProvider(LLMProvider):
    name = "ollama"
    wants_observation = True

    def __init__(
        self,
        model: str = "qwen3-vl:4b",
        *,
        host: str = DEFAULT_HOST,
        num_ctx: int = 16384,
        temperature: float = 0.1,
        keep_alive: str = "30m",
        timeout_s: float = 300.0,
        coordinate_mode: str = "auto",
        history_turns: int = 4,
        image_format: str = "jpeg",
        max_repairs: int = 2,
        transport: Callable[[str, str, dict | None, float], dict] | None = None,
        on_notice: Callable[[str], None] | None = None,
    ) -> None:
        self.model = model
        self.host = host.rstrip("/")
        self.num_ctx = num_ctx
        self.temperature = temperature
        self.keep_alive = keep_alive
        self.timeout_s = timeout_s
        self.coord_mode = coord_mode_for(model, coordinate_mode)
        self.history_turns = history_turns
        self.image_format = image_format
        self.max_repairs = max_repairs
        self._transport = transport or self._http
        self.on_notice = on_notice or (lambda s: None)
        self._caps: list[str] | None = None
        self._system = ""
        self._task = ""
        self._messages: list[dict[str, Any]] = []
        self._image_size = (0, 0)
        self._step = 0
        self._recent: list[str] = []
        self._pending_problems: list[str] = []

    # ---- HTTP ------------------------------------------------------------- #

    def _http(self, method: str, path: str, body: dict | None, timeout: float) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.host + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:500]
            try:
                detail = json.loads(detail).get("error", detail)
            except Exception:
                pass
            raise OllamaError(f"Ollama {path} HTTP {e.code}: {detail}") from None
        except (urllib.error.URLError, ConnectionError) as e:
            raise OllamaError(
                f"cannot reach Ollama at {self.host} ({getattr(e, 'reason', e)}). "
                "Is it running? Start the Ollama app or run `ollama serve`."
            ) from None
        except TimeoutError:
            raise TimeoutError(f"Ollama did not answer within {self.timeout_s:.0f}s") from None

    # ---- model info --------------------------------------------------------- #

    def installed_models(self) -> list[str]:
        return [m.get("name", "") for m in self._transport("GET", "/api/tags", None, 10).get("models", [])]

    def capabilities(self) -> list[str]:
        if self._caps is None:
            info = self._transport("POST", "/api/show", {"model": self.model}, 30)
            self._caps = list(info.get("capabilities") or [])
        return self._caps

    def check(self) -> list[str]:
        """Verify the server, the model and its vision support. Returns capabilities."""
        names = self.installed_models()
        wanted = self.model if ":" in self.model else self.model + ":latest"
        if wanted not in names and self.model not in names:
            have = ", ".join(n for n in names) or "none"
            raise OllamaError(f"model {self.model!r} is not installed in Ollama (installed: {have}). "
                              f"Install it on this machine with: ollama pull {self.model}")
        caps = self.capabilities()
        if caps and "vision" not in caps:
            raise OllamaError(f"model {self.model!r} has no vision support (capabilities: {', '.join(caps)}). "
                              "Use a vision model such as qwen3-vl:4b, qwen2.5vl:7b or gemma3:4b.")
        return caps

    # ---- chat ---------------------------------------------------------------- #

    def _request_body(self, messages: list[dict], fmt: Any = RESPONSE_SCHEMA) -> dict:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {"num_ctx": self.num_ctx, "temperature": self.temperature},
        }
        if fmt is not None:
            body["format"] = fmt
        try:
            if "thinking" in self.capabilities():
                body["think"] = False  # faster; the JSON "thought" field is our reasoning
        except OllamaError:
            pass
        return body

    def _chat(self, messages: list[dict], fmt: Any = RESPONSE_SCHEMA) -> tuple[str, Usage]:
        r = self._transport("POST", "/api/chat", self._request_body(messages, fmt), self.timeout_s)
        msg = r.get("message") or {}
        usage = Usage(int(r.get("prompt_eval_count") or 0), int(r.get("eval_count") or 0))
        return str(msg.get("content") or ""), usage

    def _payload_messages(self) -> list[dict]:
        """System + first user turn + last N exchanges; only the newest image is kept."""
        msgs = self._messages
        # msgs = [user0, assistant1, user1, assistant2, user2, ...]; rest starts with an
        # assistant message, so an even-length tail keeps the user/assistant alternation.
        head, rest = msgs[:1], msgs[1:]
        sel = head + rest[-(self.history_turns * 2):] if self.history_turns > 0 else msgs[-1:]
        out = [{"role": "system", "content": self._system}]
        last_user = max(i for i, m in enumerate(sel) if m["role"] == "user")
        for i, m in enumerate(sel):
            d = {"role": m["role"], "content": m["content"] if i == last_user else m.get("short", m["content"])}
            if i == last_user and m.get("image"):
                d["images"] = [m["image"]]
            out.append(d)
        return out

    def _user_message(self, text: str, short: str, image: Image.Image) -> None:
        self._image_size = image.size
        self._messages.append({"role": "user", "content": text, "short": short,
                               "image": encode_image(image, self.image_format)})

    def _turn(self) -> ModelTurn:
        self._step += 1
        total = Usage()
        messages = self._payload_messages()
        last_problem = ""
        for attempt in range(self.max_repairs + 1):
            content, usage = self._chat(messages)
            total += usage
            try:
                reply = parse_json_reply(content)
            except (ValueError, json.JSONDecodeError):
                last_problem = "Your reply was not a valid JSON object. Answer with the JSON object only."
                reply = None
            if reply is not None:
                done = bool(reply.get("done"))
                conv = actions_to_calls(reply.get("actions") or [], step=self._step,
                                        coord_mode=self.coord_mode, image_size=self._image_size)
                thought = str(reply.get("thought") or "").strip()
                answer = str(reply.get("answer") or "").strip()
                if done or conv.calls:
                    self._messages.append({"role": "assistant", "content": json.dumps(reply, ensure_ascii=False)})
                    if done:
                        return ModelTurn(calls=[], text=answer or thought or "Done.", usage=total)
                    for c in conv.calls:
                        c.intent = c.intent or thought
                    turn = ModelTurn(calls=conv.calls, text=thought, usage=total)
                    if conv.problems:
                        self._pending_problems = conv.problems
                    return turn
                last_problem = ("You returned no usable action: " + "; ".join(conv.problems)
                                if conv.problems else
                                "You returned no actions but done=false. Give 1-3 actions, or set done=true with an answer.")
            if attempt < self.max_repairs:
                self.on_notice(f"model reply unusable, asking again ({last_problem[:80]})")
                messages = messages + [
                    {"role": "assistant", "content": content[:2000]},
                    {"role": "user", "content": last_problem},
                ]
        return ModelTurn(calls=[], text="", usage=total,
                         blocked_reason=f"The local model kept giving unusable replies ({last_problem})")

    # ---- LLMProvider ------------------------------------------------------- #

    def start(self, task: str, screenshot: Image.Image, *, system_prompt: str,
              functions: list[FunctionSpec], observation: str = "") -> ModelTurn:
        self._system = system_prompt
        self._task = task
        self._messages = []
        self._step = 0
        self._recent = []
        self._pending_problems = []
        text = f"Task: {task}\n\n{observation}\n\nThe screenshot shows the current screen. Reply with the JSON object."
        self._user_message(text, f"Task: {task}", screenshot)
        return self._turn()

    def send_results(self, results: list[ToolResult]) -> ModelTurn:
        lines = [summarize_result(i + 1, r) for i, r in enumerate(results)]
        for p in self._pending_problems:
            lines.append(f"(ignored: {p})")
        self._pending_problems = []
        for r in results:
            self._recent.append(_signature(r.call))
        self._recent = self._recent[-6:]
        warn = ""
        if len(self._recent) >= 3 and len(set(self._recent[-3:])) == 1:
            warn = ("\nWARNING: you repeated the same action 3 times. It is not working; "
                    "try a different approach or finish with done=true.")
        shot = next((r.screenshot for r in reversed(results) if r.screenshot is not None), None)
        observation = next((r.observation for r in reversed(results) if r.observation), "")
        summary = "Results of your last actions:\n" + "\n".join(lines) + warn
        text = (f"{summary}\n\n{observation}\n\nTask (reminder): {self._task}\n"
                "Look at the new screenshot: did it work? Reply with the next JSON object.")
        if shot is None:
            shot = Image.new("RGB", self._image_size or (64, 64))
        self._user_message(text, summary, shot)
        return self._turn()

    def ping(self) -> tuple[str, Usage]:
        t0 = time.time()
        self.check()
        text, usage = self._chat([{"role": "user", "content": "Reply with exactly: OK"}], fmt=None)
        log.info("ollama ping %.1fs", time.time() - t0)
        return text.strip(), usage
