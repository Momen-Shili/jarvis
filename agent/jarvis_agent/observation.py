"""Text view of the screen for small local models: a numbered list of the visible
UI elements, with positions in the model's own coordinate system.

Small vision models are far better at picking "#12 Button 'Save'" than at
predicting exact pixel positions, so every step gets this list next to the
screenshot. The ids are the accessibility-tree ids, so ``click_element`` works
with them directly (the tree is stored in ``tools.state['ax_tree']``).
"""

from __future__ import annotations

from typing import Any, Callable

from . import accessibility as ax
from .geometry import Frame

MAX_ELEMENTS = 80
LABEL_CHARS = 60

# Roles worth listing for a small model (static text is included only when short and labelled).
LIST_ROLES = ax.ACTIONABLE_ROLES - {"AXImage", "AXTabGroup"}


def to_model_xy(frame: Frame, x: float, y: float, coord_mode: str) -> tuple[int, int]:
    ix, iy = frame.global_to_image(x, y)
    if coord_mode == "pixels":
        return int(round(ix)), int(round(iy))
    return int(round(ix * 1000 / frame.image_w)), int(round(iy * 1000 / frame.image_h))


def format_elements(tree: ax.AppTree, frame: Frame, coord_mode: str = "grid",
                    max_elements: int = MAX_ELEMENTS) -> str:
    region = frame.region
    rows: list[tuple[float, float, str]] = []
    for e in tree.elements():
        if e.role not in LIST_ROLES or e.frame is None or e.frame.w < 2 or e.frame.h < 2:
            continue
        if e.enabled is False:
            continue
        cx, cy = e.frame.center
        if not region.contains(cx, cy):
            continue
        secure = e.subrole == "AXSecureTextField"
        raw = (e.title or e.description or e.identifier) if secure else e.label
        label = " ".join(raw.split())[:LABEL_CHARS]
        if e.role == "AXStaticText" and (not label or len(label) > 40):
            continue
        if not label and e.role not in ("AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"):
            continue
        mx, my = to_model_xy(frame, cx, cy, coord_mode)
        role = e.role.removeprefix("AX")
        extra = ""
        if e.role in ("AXTextField", "AXTextArea", "AXSearchField", "AXComboBox") and e.value and not secure:
            extra = f' value="{" ".join(e.value.split())[:40]}"'
        if secure:
            extra = " (password field)"
        if e.focused:
            extra += " focused"
        rows.append((cy, cx, f'#{e.id} {role} "{label}"{extra} at ({mx},{my})'))
    rows.sort(key=lambda r: (round(r[0] / 12), r[1]))  # reading order, rows ~12pt tall
    lines = [r[2] for r in rows[:max_elements]]
    more = len(rows) - len(lines)
    head = f"Frontmost app: {tree.name}"
    if tree.windows and tree.windows[0].title:
        head += f' — window "{tree.windows[0].title[:80]}"'
    body = "\n".join(lines) if lines else "(no labelled elements found — use the screenshot)"
    tail = f"\n… {more} more elements not listed" if more > 0 else ""
    return f"{head}\nUI elements (#id role \"label\" at (x,y)):\n{body}{tail}"


def make_observer(state: dict[str, Any], coord_mode_fn: Callable[[], str],
                  tree_fn: Callable[[], ax.AppTree] | None = None) -> Callable[[Any], str]:
    """Returns ``observe_screen(shot) -> str`` for ``AgentDeps``."""

    def observe(shot) -> str:
        tree = (tree_fn or (lambda: ax.app_tree(max_nodes=2500, timeout=1.0)))()
        state["ax_tree"] = tree
        return format_elements(tree, shot.frame, coord_mode_fn())

    return observe
