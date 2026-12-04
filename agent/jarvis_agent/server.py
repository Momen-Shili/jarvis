"""`jarvis-server`: the agent process the control center supervises.

Protocol: newline-delimited JSON-RPC 2.0 over stdin (requests from the control
center) and stdout (responses + ``{"method": "event", "params": {...}}``
notifications). See protocol/schema.json. stdout carries nothing else; logs go
to the log file and stderr.

Threads: the reader thread handles requests; a task runs on a worker thread;
approvals and pause block the worker until the control center answers.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, TextIO

from PIL import Image

from . import perception as P
from .actions import Hands
from .config import Config, apply_patch, load_config, to_dict
from .graph import Controller
from .memory import Memory
from .modules import is_enabled, load_modules
from .platform import IS_WINDOWS, OS_NAME
from .protocol_types import METHODS, PROTOCOL_VERSION
from .runtime import SetupError, build_session, make_memory, make_provider, permission_problems, run_session
from .steplog import rotate, setup_logging

log = logging.getLogger("jarvis.server")

THUMB_SIDE = 960


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def thumb_b64(img: Image.Image, side: int = THUMB_SIDE) -> tuple[str, int, int]:
    im = img.convert("RGB")
    im.thumbnail((side, side))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=70)
    return base64.b64encode(buf.getvalue()).decode("ascii"), im.width, im.height


def call_dict(c) -> dict[str, Any]:
    return {"id": c.id, "name": c.name, "intent": c.intent,
            "args": {k: v for k, v in c.args.items() if not k.startswith("_") and k != "safety_decision"}}


class Server:
    def __init__(self, cfg: Config, out: TextIO, *, config_path: str | None = None,
                 session_factory: Callable[..., Any] = build_session,
                 runner: Callable[[Any], dict] = run_session,
                 memory: Memory | None | bool = True) -> None:
        self.cfg = cfg
        self.config_path = config_path
        self.out = out
        self.wlock = threading.Lock()
        self.state = "idle"
        self.task_id: str | None = None
        self.task: str | None = None
        self.step = 0
        self.controller = Controller()
        self.hands: Hands | None = None
        self.worker: threading.Thread | None = None
        self.pending: dict[str, dict[str, Any]] = {}
        self.resume_evt = threading.Event()
        self.session_factory = session_factory
        self.runner = runner
        self.memory = make_memory(cfg) if memory is True else (memory or None)
        self.mods = load_modules()
        self.recorder = None
        self.running = True
        self._pulls: set[str] = set()

    # ---- output ------------------------------------------------------------ #

    def send(self, obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False, default=str)
        with self.wlock:
            self.out.write(line + "\n")
            self.out.flush()

    def event(self, type_: str, **fields: Any) -> None:
        self.send({"jsonrpc": "2.0", "method": "event", "params": {"type": type_, **fields}})

    def set_state(self, state: str) -> None:
        self.state = state
        self.event("state_changed", state=state, task_id=self.task_id, task=self.task)

    # ---- request handling -------------------------------------------------- #

    def handle_line(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            req = json.loads(line)
        except json.JSONDecodeError as e:
            self.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"parse error: {e}"}})
            return
        rid = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        try:
            if method not in METHODS:
                raise RpcError(-32601, f"unknown method {method!r}")
            missing = [p for p in METHODS[method] if p not in params]
            if missing:
                raise RpcError(-32602, f"{method}: missing params {missing}")
            result = getattr(self, f"m_{method}")(**params)
            if rid is not None:
                self.send({"jsonrpc": "2.0", "id": rid, "result": result})
        except RpcError as e:
            self.send({"jsonrpc": "2.0", "id": rid, "error": {"code": e.code, "message": str(e)}})
        except TypeError as e:
            self.send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": str(e)}})
        except Exception as e:
            log.exception("request %s failed", method)
            self.send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": f"{type(e).__name__}: {e}"}})

    def serve(self, inp: TextIO) -> None:
        self.event("ready", version=PROTOCOL_VERSION, os=OS_NAME, pid=os.getpid())
        for line in inp:
            self.handle_line(line)
            if not self.running:
                break
        self.m_stop()  # stdin closed: the control center went away

    # ---- agent callbacks (worker thread) ----------------------------------- #

    def _confirm(self, reason: str, details: dict) -> bool:
        rid = uuid.uuid4().hex[:10]
        slot = {"evt": threading.Event(), "approved": False, "reason": reason, "call": details}
        self.pending[rid] = slot
        self.set_state("waiting_approval")
        self.event("approval_request", request_id=rid, task_id=self.task_id, reason=reason, call=details)
        while not slot["evt"].wait(0.2):
            if self.controller.stop_requested.is_set():
                break
        self.pending.pop(rid, None)
        self.event("approval_resolved", request_id=rid, approved=bool(slot["approved"]))
        if self.state == "waiting_approval":
            self.set_state("running")
        return bool(slot["approved"])

    def _on_pause(self) -> str:
        self.set_state("paused")
        self.resume_evt.clear()
        while not self.resume_evt.wait(0.2):
            if self.controller.stop_requested.is_set():
                break
        if self.controller.stop_requested.is_set():
            return "stop"
        self.set_state("running")
        return "continue"

    def _emit(self, kind: str, data: dict) -> None:
        tid = self.task_id or ""
        try:
            if kind == "observe":
                b64, w, h = thumb_b64(data["image"])
                self.event("observe", task_id=tid, step=data["step"], image=b64, width=w, height=h)
            elif kind == "model_turn":
                turn = data["turn"]
                self.step = data["step"]
                self.event("step", task_id=tid, step=data["step"], thought=turn.text,
                           actions=[call_dict(c) for c in turn.calls])
                u = data["usage"]
                self.event("cost_update", task_id=tid, input_tokens=u.input_tokens,
                           output_tokens=u.output_tokens, usd=float(data.get("cost") or 0.0))
            elif kind == "action":
                c = data["call"]
                self.event("action", task_id=tid, step=data["step"], name=c.name,
                           args=call_dict(c)["args"], intent=c.intent)
            elif kind == "action_result":
                r = data["result"]
                self.event("action_result", task_id=tid, step=data["step"], name=r.call.name,
                           output=r.output or None, error=r.error)
            elif kind == "blocked":
                self.event("blocked", task_id=tid, reason=data["reason"], call=call_dict(data["call"]))
            elif kind == "waiting":
                self.event("waiting", task_id=tid, step=data["step"], elapsed=data["elapsed"])
            elif kind == "human_override":
                self.event("human_override", task_id=tid)
            elif kind == "planned_cursor_path":
                pts = data["points"]
                self.event("planned_cursor_path", points=[[round(x, 1), round(y, 1)] for x, y in pts[::2] + pts[-1:]])
        except Exception:
            log.exception("emit %s failed", kind)

    def _run_task(self, session) -> None:
        final: dict[str, Any] = {}
        try:
            final = self.runner(session)
        except Exception as e:
            log.exception("task crashed")
            final = {"status": "error", "final_text": f"{type(e).__name__}: {e}"}
        finally:
            status = str(final.get("status", "error"))
            text = str(final.get("final_text", ""))
            self.event("task_done", task_id=self.task_id, status=status, final_text=text,
                       steps=int(final.get("step", 0)), log_dir=str(getattr(session.tlog, "dir", "")))
            if self.cfg.voice.enabled and self.cfg.voice.tts and text:
                from .voice import speak

                speak(text[:300], self.cfg.voice.tts_voice)
            self.task_id = None
            self.task = None
            self.step = 0
            self.set_state("idle")

    # ---- methods --------------------------------------------------------------- #

    def m_ping(self) -> dict:
        return {"pong": True, "version": PROTOCOL_VERSION}

    def m_get_state(self) -> dict:
        pend = next(iter(self.pending.items()), None)
        return {"state": self.state, "task": self.task, "task_id": self.task_id, "step": self.step,
                "pending_approval": ({"request_id": pend[0], "reason": pend[1]["reason"], "call": pend[1]["call"]}
                                     if pend else None)}

    def m_start_task(self, task: str, display: int | None = None) -> dict:
        if self.state != "idle":
            raise RpcError(-32001, f"busy ({self.state}); stop the current task first")
        task = task.strip()
        if not task:
            raise RpcError(-32602, "empty task")
        problems = permission_problems()
        if problems:
            raise RpcError(-32002, "\n\n".join(problems))
        self.controller = Controller()
        self.hands = self.hands or Hands(speed=self.cfg.hands.speed)
        self.hands.speed = self.cfg.hands.speed
        self.mods = load_modules()
        try:
            session = self.session_factory(
                self.cfg, task, confirm=self._confirm, on_pause=self._on_pause, emit=self._emit,
                controller=self.controller, hands=self.hands, display_index=display, memory=self.memory,
                mods=self.mods, on_notice=lambda m: self.event("notice", message=m),
            )
        except SetupError as e:
            raise RpcError(-32002, str(e)) from None
        self.task_id = session.task_id
        self.task = task
        self.step = 0
        self.set_state("running")
        self.worker = threading.Thread(target=self._run_task, args=(session,), name="jarvis-task", daemon=True)
        self.worker.start()
        return {"task_id": session.task_id}

    def m_pause(self) -> dict:
        if self.state in ("running", "waiting_approval"):
            self.controller.pause()
            self.event("notice", message="Pausing after the current action…")
            return {"ok": True}
        return {"ok": False}

    def m_resume(self) -> dict:
        self.controller.pause_requested.clear()
        self.resume_evt.set()
        return {"ok": self.state in ("paused", "running")}

    def m_stop(self) -> dict:
        if self.state == "idle":
            return {"ok": False}
        self.controller.stop()
        if self.hands:
            self.hands.cancel.set()
            self.hands.release_all()
        self.resume_evt.set()
        for slot in list(self.pending.values()):
            slot["approved"] = False
            slot["evt"].set()
        self.set_state("stopping")
        return {"ok": True}

    def _resolve(self, request_id: str, approved: bool) -> dict:
        slot = self.pending.get(request_id)
        if slot is None:
            return {"ok": False}
        slot["approved"] = approved
        slot["evt"].set()
        return {"ok": True}

    def m_approve(self, request_id: str) -> dict:
        return self._resolve(request_id, True)

    def m_deny(self, request_id: str) -> dict:
        return self._resolve(request_id, False)

    def m_get_config(self) -> dict:
        return {"config": to_dict(self.cfg)}

    def m_set_config(self, patch: dict) -> dict:
        apply_patch(self.cfg, patch)
        if "memory" in patch:
            self.memory = make_memory(self.cfg)
        return {"config": to_dict(self.cfg)}

    def m_get_modules(self) -> dict:
        self.mods = load_modules()
        return {"modules": [m.to_dict() for m in self.mods.values()],
                "enabled": {mid: is_enabled(m, self.cfg) for mid, m in self.mods.items()},
                "settings": self.cfg.module_settings}

    def m_set_module(self, id: str, enabled: bool | None = None, settings: dict | None = None) -> dict:
        if id not in self.mods:
            raise RpcError(-32602, f"unknown module {id!r}")
        if enabled is not None:
            self.cfg.modules[id] = bool(enabled)
        if settings:
            self.cfg.module_settings.setdefault(id, {}).update(settings)
        if id == "memory":
            from .modules import apply_module_settings

            apply_module_settings(self.cfg, self.mods)
            self.memory = make_memory(self.cfg)
        return {"ok": True}

    def m_get_history(self, limit: int | None = None) -> dict:
        return {"tasks": self.memory.history(limit or 50) if self.memory else []}

    def m_get_task_log(self, task_id: str | None = None, dir: str | None = None) -> dict:
        path = None
        if dir:
            path = Path(dir)
        elif task_id and self.memory:
            row = self.memory.task(task_id)
            if row and row.get("log_dir"):
                path = Path(row["log_dir"])
        if path is None:
            raise RpcError(-32602, "unknown task")
        root = Path(self.cfg.logging.dir).resolve()
        if root not in path.resolve().parents:
            raise RpcError(-32602, "log directory outside the Jarvis log folder")
        f = path / "steps.jsonl"
        events = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()] if f.exists() else []
        return {"events": events}

    def m_memory_notes(self) -> dict:
        if not self.memory:
            return {"notes": [], "prefs": {}}
        return {"notes": self.memory.notes(), "prefs": self.memory.prefs()}

    def m_memory_add(self, text: str) -> dict:
        if not self.memory:
            raise RpcError(-32002, "memory is disabled")
        return {"id": self.memory.add_note(text.strip(), source="user")}

    def m_memory_delete(self, id: int) -> dict:
        if self.memory:
            self.memory.delete_note(int(id))
        return {"ok": bool(self.memory)}

    def m_list_models(self) -> dict:
        b = self.cfg.brain
        if b.provider == "ollama":
            from .bench import vision_models
            from .llm.ollama import OllamaProvider

            models = vision_models(OllamaProvider(host=b.ollama_host))
        else:
            models = [b.model, *b.fallback_models]
        return {"provider": b.provider, "models": models, "current": b.model}

    def m_check_brain(self) -> dict:
        try:
            p = make_provider(self.cfg)
            t0 = time.time()
            text, usage = p.ping()
            return {"ok": True, "message": f"{self.cfg.brain.model} answered {text[:40]!r} in {time.time() - t0:.1f}s"}
        except Exception as e:
            return {"ok": False, "message": f"{type(e).__name__}: {e}"}

    def m_check_setup(self) -> dict:
        checks: list[dict[str, Any]] = []

        def add(name: str, ok: bool, detail: str = "", fix: str = "") -> None:
            checks.append({"name": name, "ok": ok, "detail": detail, "fix": fix})

        if not IS_WINDOWS:
            add("Screen Recording", P.screen_recording_granted(), "", P.SCREEN_RECORDING_HELP)
            add("Accessibility", P.accessibility_granted(), "", P.ACCESSIBILITY_HELP)
        else:
            try:
                import uiautomation  # noqa: F401

                add("UI Automation", True, "uiautomation package available")
            except Exception as e:
                add("UI Automation", False, str(e), "cd agent && uv sync")
            try:
                from .platform import windows as w32

                add("DPI awareness", w32.DPI_MODE.startswith("per-monitor"), w32.DPI_MODE)
                elevated = w32.process_elevated(None)
                add("Runs as administrator", True, "yes" if elevated else
                    "no (Jarvis cannot click in windows that run as administrator)")
            except Exception as e:
                add("Win32 backend", False, str(e))
        try:
            d = P.list_displays()
            add("Displays", bool(d), ", ".join(x.name or str(x.index) for x in d))
        except Exception as e:
            add("Displays", False, str(e))
        brain = self.m_check_brain() if self.cfg.brain.provider == "ollama" else {"ok": True, "message": "skipped"}
        add(f"Brain ({self.cfg.brain.provider}: {self.cfg.brain.model})", brain["ok"], brain["message"],
            f"Install Ollama from ollama.com, then: ollama pull {self.cfg.brain.model}")
        if self.cfg.voice.enabled:
            try:
                import faster_whisper  # noqa: F401
                import sounddevice  # noqa: F401

                add("Voice", True, "faster-whisper + sounddevice installed")
            except Exception:
                add("Voice", False, "optional packages missing", "cd agent && uv sync --extra voice")
        return {"os": OS_NAME, "checks": checks}

    def m_voice_start(self) -> dict:
        from .voice import Recorder

        if self.recorder is None:
            self.recorder = Recorder(self.cfg.voice.stt_model, self.cfg.voice.language)
        self.recorder.start()
        return {"ok": True}

    def m_voice_stop(self, run: bool | None = None) -> dict:
        if self.recorder is None:
            return {"text": ""}
        text = self.recorder.stop()
        self.event("voice_transcript", text=text)
        if run and text and self.state == "idle":
            self.m_start_task(text)
        return {"text": text}

    def m_speak(self, text: str) -> dict:
        from .voice import speak

        speak(text, self.cfg.voice.tts_voice)
        return {"ok": True}

    # ---- setup wizard ------------------------------------------------------ #

    def m_system_info(self) -> dict:
        from . import ollama_setup
        from .hardware import MODELS, detect, recommend

        hw = detect()
        return {"hardware": hw.to_dict(), "recommendation": recommend(hw).to_dict(),
                "ollama": ollama_setup.status(self.cfg.brain.ollama_host), "models": MODELS}

    def m_ollama_status(self) -> dict:
        from . import ollama_setup

        return ollama_setup.status(self.cfg.brain.ollama_host)

    def m_ollama_start(self) -> dict:
        from . import ollama_setup

        return ollama_setup.start(self.cfg.brain.ollama_host)

    def m_ollama_install(self) -> dict:
        from . import ollama_setup

        def work() -> None:
            r = ollama_setup.install(lambda line: self.event("install_log", message=line))
            if r["ok"]:
                ollama_setup.start(self.cfg.brain.ollama_host)
            self.event("install_done", ok=bool(r["ok"]), message=str(r["message"]))

        threading.Thread(target=work, name="jarvis-ollama-install", daemon=True).start()
        return {"started": True}

    def m_pull_model(self, model: str) -> dict:
        from . import ollama_setup

        model = model.strip()
        if not model or any(c.isspace() for c in model):
            raise RpcError(-32602, "bad model name")
        if model in self._pulls:
            return {"started": False}
        self._pulls.add(model)

        def work() -> None:
            try:
                r = ollama_setup.pull(self.cfg.brain.ollama_host, model,
                                      lambda p: self.event("pull_progress", model=model, **p))
            finally:
                self._pulls.discard(model)
            self.event("pull_done", model=model, ok=bool(r["ok"]), message=str(r["message"]))

        threading.Thread(target=work, name="jarvis-pull", daemon=True).start()
        return {"started": True}

    def m_shutdown(self) -> dict:
        self.m_stop()
        self.running = False
        return {"ok": True}


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="jarvis-server", description=__doc__)
    ap.add_argument("--config", help="path to config.toml (default: JARVIS_CONFIG or the support dir)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)

    # Protocol on the real stdout; anything else printed goes to stderr.
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", newline="\n")  # type: ignore[attr-defined]
        except Exception:
            pass
    proto_out = sys.stdout
    sys.stdout = sys.stderr

    cfg = load_config(a.config)
    setup_logging(cfg.logging.dir, a.verbose)
    rotate(Path(cfg.logging.dir) / "tasks", cfg.logging.keep_days, cfg.logging.max_total_mb)
    server = Server(cfg, proto_out, config_path=a.config)
    try:
        server.serve(sys.stdin)
    finally:
        if server.hands:
            server.hands.release_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
