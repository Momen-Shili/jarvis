"""Custom functions offered to the model alongside Computer Use."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..actions import Hands
from ..llm.base import FunctionSpec, ToolCall
from . import applescript, shell, ui_elements


@dataclass
class ToolBox:
    hands: Hands
    state: dict[str, Any] = field(default_factory=dict)  # e.g. last AX tree

    @property
    def specs(self) -> list[FunctionSpec]:
        return [ui_elements.GET_SPEC, ui_elements.CLICK_SPEC, applescript.SPEC, shell.SPEC]

    @property
    def names(self) -> set[str]:
        return {s.name for s in self.specs}

    def run(self, call: ToolCall) -> dict[str, Any]:
        handlers: dict[str, Callable[[dict], dict]] = {
            "get_ui_elements": lambda a: ui_elements.get_ui_elements(self.state, **a),
            "click_element": lambda a: ui_elements.click_element(self.state, self.hands, **a),
            "run_applescript": lambda a: applescript.run_applescript(**a),
            "run_shell": lambda a: shell.run_shell(**a),
        }
        args = {k: v for k, v in call.args.items() if k not in ("intent", "safety_decision")}
        return handlers[call.name](args)


# Functions that always need a human yes until milestone 4 adds the safety layer.
NEEDS_APPROVAL = {"run_applescript", "run_shell"}
