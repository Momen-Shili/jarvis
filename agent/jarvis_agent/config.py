"""Agent configuration.

The Rust control center owns ``config.toml`` in the support directory
(macOS: ~/Library/Application Support/Jarvis, Windows: %APPDATA%\\Jarvis). The
agent only reads it (and gets live changes over IPC); missing file or keys fall
back to the defaults below. API keys never live in this file: they come from
the environment (set by the control center from the OS keychain).
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

import sys

if sys.platform == "win32":
    SUPPORT_DIR = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "Jarvis"
    LOG_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Jarvis" / "Logs"
else:
    SUPPORT_DIR = Path.home() / "Library/Application Support/Jarvis"
    LOG_DIR = Path.home() / "Library/Logs/Jarvis"
CONFIG_PATH = SUPPORT_DIR / "config.toml"


@dataclass
class BrainConfig:
    provider: str = "ollama"  # ollama (local) | gemini
    # Ollama: any installed vision model (`ollama list`). Good small choices:
    # qwen3-vl:4b (default), qwen3-vl:8b, qwen2.5vl:7b, gemma3:4b. Run `jarvis bench`.
    # Gemini Computer Use: gemini-4-hydrogen, gemini-4-neon, gemini-3.5-flash-lite, ...
    model: str = "qwen3-vl:4b"
    # Gemini only: tried in order when the model is overloaded at the start of a task.
    fallback_models: list[str] = field(default_factory=list)
    thinking_level: str = "low"  # Gemini: low | medium | high | xhigh ("" = model default)
    temperature: float | None = None
    max_steps: int = 40
    screenshot_max_side: int = 1280
    prompt_injection_detection: bool = True
    image_format: str = "jpeg"  # jpeg (smaller, faster) | png
    request_timeout_s: float = 300.0
    # Ollama
    ollama_host: str = "http://127.0.0.1:11434"
    num_ctx: int = 16384
    keep_alive: str = "30m"
    coordinate_mode: str = "auto"  # auto | grid (0-1000) | pixels
    history_turns: int = 4
    # Pricing is not on the Computer Use docs page: set USD per 1M tokens from
    # ai.google.dev/pricing to get cost estimates (0 = show tokens only).
    price_input_per_mtok: float = 0.0
    price_output_per_mtok: float = 0.0


@dataclass
class HandsConfig:
    speed: str = "normal"  # slow | normal | fast
    human_override: bool = True  # pause when the user moves the mouse / types during a task


@dataclass
class SafetyConfig:
    level: str = "normal"  # strict | normal | autonomous
    # Categories that always need a yes, whatever the level (see safety.CATEGORIES).
    always_ask: list[str] = field(default_factory=lambda: [
        "delete_files", "send_message", "purchase", "personal_data_form",
        "system_settings", "admin", "install_software",
    ])
    # Per-app rules: app name (process / app name, case-insensitive) -> allow | ask | block.
    app_rules: dict[str, str] = field(default_factory=dict)
    block_password_managers: bool = True
    # Shell commands that run without asking (first word / cmdlet). Empty = OS default list.
    shell_allowlist: list[str] = field(default_factory=list)


@dataclass
class MemoryConfig:
    enabled: bool = True
    db_path: str = ""  # default: <support dir>/memory.sqlite3
    # Optional semantic recall through an Ollama embedding model you installed
    # yourself (e.g. "nomic-embed-text"). Empty = keyword search only.
    embedding_model: str = ""
    recall_limit: int = 5


@dataclass
class VoiceConfig:
    enabled: bool = False
    stt_model: str = "base"  # faster-whisper model size (needs the `voice` extra)
    language: str = ""  # "" = auto-detect
    tts: bool = True  # speak short status lines and final answers
    tts_voice: str = ""  # macOS `say -v` name / Windows SAPI voice name


@dataclass
class LoggingConfig:
    dir: str = str(LOG_DIR)
    keep_days: int = 14
    max_total_mb: int = 500
    thumbnail_side: int = 640


@dataclass
class Config:
    brain: BrainConfig = field(default_factory=BrainConfig)
    hands: HandsConfig = field(default_factory=HandsConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    # Module id -> enabled, and module id -> settings (see modules/*/manifest.toml).
    modules: dict[str, bool] = field(default_factory=dict)
    module_settings: dict[str, dict[str, Any]] = field(default_factory=dict)


def _merge(obj: Any, data: dict) -> Any:
    for f in fields(obj):
        if f.name not in data:
            continue
        cur, val = getattr(obj, f.name), data[f.name]
        if is_dataclass(cur) and isinstance(val, dict):
            _merge(cur, val)
        else:
            setattr(obj, f.name, val)
    return obj


def apply_patch(cfg: Config, patch: dict) -> Config:
    """Merge a partial config (e.g. sent live by the control center)."""
    return _merge(cfg, patch)


def to_dict(obj: Any) -> Any:
    if is_dataclass(obj):
        return {f.name: to_dict(getattr(obj, f.name)) for f in fields(obj)}
    if isinstance(obj, dict):
        return {k: to_dict(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [to_dict(v) for v in obj]
    return obj


def load_config(path: Path | str | None = None) -> Config:
    p = Path(path) if path else Path(os.environ.get("JARVIS_CONFIG", CONFIG_PATH))
    cfg = Config()
    if p.exists():
        with open(p, "rb") as f:
            _merge(cfg, tomllib.load(f))
    return cfg


def api_key(provider: str = "gemini") -> str | None:
    if provider == "gemini":
        return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    return None
