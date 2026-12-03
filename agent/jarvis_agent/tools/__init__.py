"""Custom functions offered to the model alongside the computer actions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..actions import Hands
from ..llm.base import FunctionSpec, ToolCall
from ..platform import IS_WINDOWS
from . import apps, applescript, shell, ui_elements


@dataclass
class ToolBox:
    hands: Hands
    state: dict[str, Any] = field(default_factory=dict)  # e.g. last AX tree
    disabled: set[str] = field(default_factory=set)  # tools turned off by modules/settings

    @property
    def specs(self) -> list[FunctionSpec]:
        specs = [ui_elements.GET_SPEC, ui_elements.CLICK_SPEC, apps.OPEN_APP_SPEC, apps.OPEN_URL_SPEC]
        if not IS_WINDOWS:
            specs.append(applescript.SPEC)
        specs.append(shell.SPEC)
        return [s for s in specs if s.name not in self.disabled]

    @property
    def names(self) -> set[str]:
        return {s.name for s in self.specs}

    def run(self, call: ToolCall) -> dict[str, Any]:
        handlers: dict[str, Callable[[dict], dict]] = {
            "get_ui_elements": lambda a: ui_elements.get_ui_elements(self.state, **a),
            "click_element": lambda a: ui_elements.click_element(self.state, self.hands, **a),
            "run_applescript": lambda a: applescript.run_applescript(**a),
            "run_shell": lambda a: shell.run_shell(**a),
            "open_app": lambda a: apps.open_app(a.get("app", ""), self.hands),
            "open_url": lambda a: apps.open_url(**a),
        }
        args = {k: v for k, v in call.args.items() if k not in ("intent", "safety_decision", "_blocked_reason")}
        return handlers[call.name](args)


# Functions that always need a human yes when no safety policy is configured.
NEEDS_APPROVAL = {"run_applescript", "run_shell"}
