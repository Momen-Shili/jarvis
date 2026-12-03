"""Agent configuration.

The Rust control center owns ``~/Library/Application Support/Jarvis/config.toml``
(milestone 5+). The agent only reads it; missing file or keys fall back to the
defaults below. The API key never lives in this file: it comes from the
``GEMINI_API_KEY`` environment variable (later: macOS Keychain via the app).
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

SUPPORT_DIR = Path.home() / "Library/Application Support/Jarvis"
LOG_DIR = Path.home() / "Library/Logs/Jarvis"
CONFIG_PATH = SUPPORT_DIR / "config.toml"


@dataclass
class BrainConfig:
    provider: str = "gemini"
    # Computer Use capable models (ai.google.dev / aistudio docs, Dec 2026):
    # gemini-4-carbon, gemini-4-argon, gemini-4-neon, gemini-4-hydrogen,
    # gemini-3.8-flash, gemini-3.5-flash-lite, gemini-3-flash-preview
    model: str = "gemini-4-hydrogen"
    # Tried in order when the model is overloaded at the start of a task.
    fallback_models: list[str] = field(default_factory=lambda: ["gemini-4-neon", "gemini-3.5-flash-lite"])
    thinking_level: str = "low"  # low | medium | high | xhigh ("" = model default)
    temperature: float | None = None
    max_steps: int = 40
    screenshot_max_side: int = 1440
    prompt_injection_detection: bool = True
    image_format: str = "jpeg"  # jpeg (smaller, faster upload) | png
    request_timeout_s: float = 120.0
    # Pricing is not on the Computer Use docs page: set USD per 1M tokens from
    # ai.google.dev/pricing to get cost estimates (0 = show tokens only).
    price_input_per_mtok: float = 0.0
    price_output_per_mtok: float = 0.0


@dataclass
class HandsConfig:
    speed: str = "normal"  # slow | normal | fast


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
    logging: LoggingConfig = field(default_factory=LoggingConfig)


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
