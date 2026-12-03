"""Human override: if the user grabs the mouse during a task, Jarvis pauses.

Cross-platform and permission-free: a watcher thread polls the cursor at 30 Hz
and compares it with where ``Hands`` last put it. A jump of more than
``threshold`` pixels that Jarvis did not make means a human is moving the
mouse, so ``hands.interrupt`` is set; the next action raises ``Interrupted``
and the agent loop pauses and asks the user what to do.

(The keyboard side - Esc twice - is handled by the control center's global
hook, which also ignores Jarvis's own tagged events.)
"""

from __future__ import annotations

import logging
import math
import threading
from typing import Callable

from .actions import Hands

log = logging.getLogger("jarvis.override")


class OverrideWatcher:
    def __init__(self, hands: Hands, *, threshold: float = 12.0, hz: float = 30.0,
                 cursor: Callable[[], tuple[float, float]] | None = None,
                 on_override: Callable[[], None] | None = None) -> None:
        self.hands = hands
        self.threshold = threshold
        self.period = 1.0 / hz
        self.cursor = cursor or hands.backend.cursor_position
        self.on_override = on_override or (lambda: None)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._baseline: tuple[float, float] | None = None

    def start(self) -> "OverrideWatcher":
        self._baseline = self.cursor()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="jarvis-override", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(1.0)

    def check_once(self) -> bool:
        """One poll; returns True if an override was detected."""
        pos = self.cursor()
        expected = self.hands.expected_cursor or self._baseline
        if self.hands.busy.is_set():
            # Jarvis is moving: only a large deviation from its own path counts.
            limit = self.threshold * 6
        else:
            limit = self.threshold
        if expected is None:
            self._baseline = pos
            return False
        if math.dist(pos, expected) > limit:
            if not self.hands.interrupt.is_set():
                log.info("human override: cursor at %s, expected %s", pos, expected)
                self.hands.interrupt.set()
                self.on_override()
            # Re-baseline so one grab produces one override.
            self.hands.expected_cursor = pos
            self._baseline = pos
            return True
        return False

    def _run(self) -> None:
        while not self._stop.wait(self.period):
            try:
                self.check_once()
            except Exception:  # never crash the agent because of the watcher
                log.debug("override poll failed", exc_info=True)
