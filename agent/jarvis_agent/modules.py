"""Modules: optional capabilities described by ``modules/<id>/manifest.toml``.

The same manifests drive the control center's auto-generated Modules page
(toggle + settings form). A manifest declares the tools the module provides
(they are hidden from the model when the module is off), typed settings with
defaults, and optionally a text setting appended to the system prompt.
"""

from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import SUPPORT_DIR, Config
from .platform import OS_NAME

SETTING_TYPES = {"bool", "int", "float", "string", "text", "enum", "list"}


@dataclass
class Setting:
    key: str
    type: str
    label: str = ""
    help: str = ""
    default: Any = None
    options: list[str] = field(default_factory=list)
    min: float | None = None
    max: float | None = None


@dataclass
class Module:
    id: str
    name: str
    description: str = ""
    version: str = "0"
    default_enabled: bool = True
    platforms: list[str] = field(default_factory=lambda: ["macos", "windows"])
    tools: list[str] = field(default_factory=list)
    prompt_setting: str = ""
    settings: list[Setting] = field(default_factory=list)
    path: str = ""

    @property
    def supported(self) -> bool:
        return OS_NAME in self.platforms

    def to_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k != "settings"}
        d["settings"] = [s.__dict__ for s in self.settings]
        d["supported"] = self.supported
        return d


class ManifestError(ValueError):
    pass


def parse_manifest(data: dict, path: str = "") -> Module:
    for k in ("id", "name"):
        if not isinstance(data.get(k), str) or not data[k]:
            raise ManifestError(f"{path}: missing '{k}'")
    settings = []
    for s in data.get("settings", []):
        if s.get("type") not in SETTING_TYPES:
            raise ManifestError(f"{path}: setting {s.get('key')!r} has bad type {s.get('type')!r}")
        if s["type"] == "enum" and not s.get("options"):
            raise ManifestError(f"{path}: enum setting {s.get('key')!r} needs options")
        settings.append(Setting(**{k: v for k, v in s.items() if k in Setting.__dataclass_fields__}))
    known = {k: v for k, v in data.items() if k in Module.__dataclass_fields__ and k != "settings"}
    return Module(**known, settings=settings, path=path)


def module_dirs() -> list[Path]:
    dirs = []
    if os.environ.get("JARVIS_MODULES_DIR"):
        dirs.append(Path(os.environ["JARVIS_MODULES_DIR"]))
    # repo checkout: <repo>/modules next to <repo>/agent
    dirs.append(Path(__file__).resolve().parents[2] / "modules")
    dirs.append(SUPPORT_DIR / "modules")  # user-installed
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).parent / "modules")
    return dirs


def load_modules(dirs: list[Path] | None = None) -> dict[str, Module]:
    mods: dict[str, Module] = {}
    for d in dirs or module_dirs():
        if not d.is_dir():
            continue
        for mf in sorted(d.glob("*/manifest.toml")):
            with open(mf, "rb") as f:
                m = parse_manifest(tomllib.load(f), str(mf))
            mods.setdefault(m.id, m)  # first directory wins
    return mods


def is_enabled(m: Module, cfg: Config) -> bool:
    return m.supported and bool(cfg.modules.get(m.id, m.default_enabled))


def setting(cfg: Config, module_id: str, key: str, mods: dict[str, Module] | None = None) -> Any:
    v = cfg.module_settings.get(module_id, {}).get(key)
    if v is not None:
        return v
    m = (mods or load_modules()).get(module_id)
    s = next((s for s in (m.settings if m else []) if s.key == key), None)
    return s.default if s else None


def disabled_tools(cfg: Config, mods: dict[str, Module]) -> set[str]:
    off: set[str] = set()
    for m in mods.values():
        if not is_enabled(m, cfg):
            off.update(m.tools)
    return off


def extra_prompt(cfg: Config, mods: dict[str, Module]) -> str:
    parts = []
    for m in mods.values():
        if m.prompt_setting and is_enabled(m, cfg):
            text = str(setting(cfg, m.id, m.prompt_setting, mods) or "").strip()
            if text:
                parts.append(f"## {m.name} (from the user)\n{text}")
    return "\n\n".join(parts)


def apply_module_settings(cfg: Config, mods: dict[str, Module]) -> Config:
    """Map module settings onto the typed config sections the agent uses."""
    def on(mid: str) -> bool:
        return mid in mods and is_enabled(mods[mid], cfg)

    allow = setting(cfg, "shell", "allowlist", mods)
    if allow:
        cfg.safety.shell_allowlist = list(allow)
    cfg.memory.enabled = on("memory") if "memory" in mods else cfg.memory.enabled
    if "memory" in mods:
        cfg.memory.recall_limit = int(setting(cfg, "memory", "recall_limit", mods) or 0)
        cfg.memory.embedding_model = str(setting(cfg, "memory", "embedding_model", mods) or "")
    if "voice" in mods:
        cfg.voice.enabled = on("voice")
        cfg.voice.stt_model = str(setting(cfg, "voice", "stt_model", mods) or "base")
        cfg.voice.tts = bool(setting(cfg, "voice", "tts", mods))
        cfg.voice.language = str(setting(cfg, "voice", "language", mods) or "")
    if "human-override" in mods:
        cfg.hands.human_override = on("human-override")
    return cfg
