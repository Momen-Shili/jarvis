"""Provider-neutral LLM interface. The agent graph only talks to these types.

A provider is *stateful per task*: ``start`` opens a conversation with the task
and first screenshot, ``send_results`` returns the outcome of every tool call
from the previous turn and gets the next turn.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from PIL import Image


@dataclass(frozen=True)
class FunctionSpec:
    """A custom function the model may call next to the built-in computer actions."""

    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema (type: object)


@dataclass
class SafetyDecision:
    decision: str  # e.g. "require_confirmation", "blocked"
    explanation: str = ""

    @property
    def needs_confirmation(self) -> bool:
        return self.decision == "require_confirmation"

    @property
    def blocked(self) -> bool:
        return self.decision in ("blocked", "block", "deny", "prompt_injection")


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]
    intent: str = ""
    safety: SafetyDecision | None = None


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0

    def __iadd__(self, o: "Usage") -> "Usage":
        self.input_tokens += o.input_tokens
        self.output_tokens += o.output_tokens
        self.thinking_tokens += o.thinking_tokens
        return self


@dataclass
class ModelTurn:
    calls: list[ToolCall] = field(default_factory=list)
    text: str = ""  # model prose (final answer when there are no calls)
    usage: Usage = field(default_factory=Usage)
    blocked_reason: str = ""  # set when the provider refused / flagged the turn

    @property
    def done(self) -> bool:
        return not self.calls


@dataclass
class ToolResult:
    call: ToolCall
    output: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    screenshot: Image.Image | None = None  # screen after the action
    safety_acknowledged: bool = False
    observation: str = ""  # text view of the screen after the action (e.g. numbered UI elements)


class LLMProvider(ABC):
    name: str = "base"

    @abstractmethod
    def start(self, task: str, screenshot: Image.Image, *, system_prompt: str,
              functions: list[FunctionSpec], observation: str = "") -> ModelTurn: ...

    @abstractmethod
    def send_results(self, results: list[ToolResult]) -> ModelTurn: ...

    def estimate_cost_usd(self, usage: Usage) -> float:
        return 0.0

    # Providers that drive the screen through a numbered element list (small local
    # models) set this; the agent loop then builds that list every step.
    wants_observation: bool = False
