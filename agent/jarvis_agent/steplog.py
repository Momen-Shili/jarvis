"""Per-task step logs: JSONL + screenshot thumbnails under ~/Library/Logs/Jarvis/.

Layout::

    ~/Library/Logs/Jarvis/
        agent.log                          rotating text log
        tasks/2026-12-03/<task_id>/
            steps.jsonl                    one JSON object per event
            step-003.jpg                   thumbnail of the screen the model saw

Secrets (the API key and anything that looks like a Google API key) are
redacted from every line before it is written.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import re
import shutil
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PIL import Image

_KEY_PATTERN = re.compile(r"AIza[0-9A-Za-z_\-]{30,}")


def _secrets() -> list[str]:
    return [v for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY") if (v := os.environ.get(k)) and len(v) >= 8]


def redact(text: str) -> str:
    for s in _secrets():
        text = text.replace(s, "[REDACTED]")
    return _KEY_PATTERN.sub("[REDACTED]", text)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


def setup_logging(log_dir: str | Path, verbose: bool = False) -> None:
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("jarvis")
    root.setLevel(logging.DEBUG)
    if any(getattr(h, "_jarvis", False) for h in root.handlers):
        return
    fh = logging.handlers.RotatingFileHandler(log_dir / "agent.log", maxBytes=5_000_000, backupCount=5)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    fh.setLevel(logging.DEBUG)
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    sh.setLevel(logging.DEBUG if verbose else logging.WARNING)
    for h in (fh, sh):
        h.addFilter(RedactingFilter())
        h._jarvis = True  # type: ignore[attr-defined]
        root.addHandler(h)


def rotate(tasks_dir: Path, keep_days: int, max_total_mb: int) -> list[Path]:
    """Delete day folders older than ``keep_days``, then oldest tasks until under the size cap."""
    removed: list[Path] = []
    if not tasks_dir.exists():
        return removed
    cutoff = (datetime.now() - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    for day in sorted(p for p in tasks_dir.iterdir() if p.is_dir()):
        if day.name < cutoff:
            shutil.rmtree(day, ignore_errors=True)
            removed.append(day)

    def size(p: Path) -> int:
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())

    tasks = sorted((t for d in tasks_dir.iterdir() if d.is_dir() for t in d.iterdir() if t.is_dir()),
                   key=lambda t: t.stat().st_mtime)
    total = sum(size(t) for t in tasks)
    limit = max_total_mb * 1024 * 1024
    while tasks and total > limit:
        t = tasks.pop(0)
        total -= size(t)
        shutil.rmtree(t, ignore_errors=True)
        removed.append(t)
    return removed


class TaskLog:
    def __init__(self, root: str | Path, task: str, *, thumbnail_side: int = 640,
                 task_id: str | None = None) -> None:
        self.task_id = task_id or f"{datetime.now():%H%M%S}-{uuid.uuid4().hex[:6]}"
        self.dir = Path(root) / "tasks" / f"{datetime.now():%Y-%m-%d}" / self.task_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "steps.jsonl"
        self.thumbnail_side = thumbnail_side
        self.event("task_started", task=task)

    def event(self, kind: str, **data: Any) -> dict:
        rec = {"ts": time.time(), "task_id": self.task_id, "event": kind, **data}
        line = redact(json.dumps(rec, ensure_ascii=False, default=str))
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        return rec

    def thumbnail(self, step: int, image: Image.Image) -> str:
        im = image.convert("RGB")
        im.thumbnail((self.thumbnail_side, self.thumbnail_side))
        p = self.dir / f"step-{step:03d}.jpg"
        im.save(p, quality=70)
        return p.name
