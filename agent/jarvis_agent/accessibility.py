"""Accessibility tree of an app: windows and elements with role, title, value, frame.

macOS: the AX API. Windows: UI Automation (``platform/win_uia.py``), with roles
mapped to AX names. Frames are in global desktop coordinates — the same space
the input backend uses — so an element can be clicked at ``element.frame.center``.

Secure text fields (passwords) never have their value read.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any, Iterator

from .geometry import Rect
from .platform import IS_WINDOWS

# Roles worth showing to the model / clicking.
ACTIONABLE_ROLES = {
    "AXButton", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton",
    "AXComboBox", "AXTextField", "AXTextArea", "AXSearchField", "AXSlider",
    "AXLink", "AXMenuItem", "AXMenuBarItem", "AXTab", "AXTabGroup", "AXCell",
    "AXRow", "AXDisclosureTriangle", "AXIncrementor", "AXColorWell",
    "AXSegmentedControl", "AXStaticText", "AXImage", "AXDockItem",
}
TEXT_LIMIT = 200
AX_ERROR_API_DISABLED = -25211


class AccessibilityError(RuntimeError):
    pass


@dataclass
class UIElement:
    id: int
    role: str
    subrole: str = ""
    title: str = ""
    value: str = ""
    description: str = ""
    identifier: str = ""
    enabled: bool | None = None
    focused: bool | None = None
    frame: Rect | None = None
    depth: int = 0
    children: list["UIElement"] = field(default_factory=list)
    ref: Any = field(default=None, repr=False, compare=False)  # AXUIElementRef

    @property
    def label(self) -> str:
        return self.title or self.description or self.value or self.identifier

    @property
    def actionable(self) -> bool:
        return self.role in ACTIONABLE_ROLES

    def walk(self) -> Iterator["UIElement"]:
        yield self
        for c in self.children:
            yield from c.walk()

    def to_dict(self, recursive: bool = True) -> dict:
        d: dict[str, Any] = {"id": self.id, "role": self.role}
        for k in ("subrole", "title", "value", "description", "identifier"):
            v = getattr(self, k)
            if v:
                d[k] = v
        if self.enabled is False:
            d["enabled"] = False
        if self.focused:
            d["focused"] = True
        if self.frame:
            f = self.frame
            d["frame"] = [round(f.x, 1), round(f.y, 1), round(f.w, 1), round(f.h, 1)]
        if recursive and self.children:
            d["children"] = [c.to_dict() for c in self.children]
        return d


@dataclass
class AppTree:
    name: str
    bundle_id: str
    pid: int
    windows: list[UIElement]
    truncated: bool = False

    def elements(self) -> Iterator[UIElement]:
        for w in self.windows:
            yield from w.walk()

    def find(self, element_id: int) -> UIElement | None:
        return next((e for e in self.elements() if e.id == element_id), None)

    def to_dict(self) -> dict:
        return {
            "app": self.name,
            "bundle_id": self.bundle_id,
            "pid": self.pid,
            "truncated": self.truncated,
            "windows": [w.to_dict() for w in self.windows],
        }

    def outline(self, actionable_only: bool = False) -> str:
        """Compact text form, one element per line — what the model will see."""
        lines = [f"{self.name} ({self.bundle_id}) pid={self.pid}"]
        for e in self.elements():
            if actionable_only and not (e.actionable or e.role == "AXWindow"):
                continue
            if actionable_only and not e.frame:
                continue
            f = e.frame
            box = f"[{f.x:.0f},{f.y:.0f} {f.w:.0f}x{f.h:.0f}]" if f else "[no frame]"
            lab = e.label.replace("\n", " ")
            lab = f' "{lab[:80]}"' if lab else ""
            flags = (" disabled" if e.enabled is False else "") + (" focused" if e.focused else "")
            indent = "" if actionable_only else "  " * e.depth
            lines.append(f"{indent}#{e.id} {e.role.removeprefix('AX')}{lab} {box}{flags}")
        if self.truncated:
            lines.append("… (truncated)")
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# pyobjc plumbing
# --------------------------------------------------------------------------- #


def _AS():
    import ApplicationServices as AS

    return AS


def _attr(el, name: str):
    err, val = _AS().AXUIElementCopyAttributeValue(el, name, None)
    if err == AX_ERROR_API_DISABLED:
        raise AccessibilityError("Accessibility permission missing (kAXErrorAPIDisabled)")
    return val if err == 0 else None


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return ""
    if isinstance(v, (str, int, float)):  # pyobjc bridges NSString/NSNumber to these
        s = str(v)
    elif hasattr(v, "string"):  # NSAttributedString
        s = str(v.string())
    else:  # AXValue structs, element refs, arrays: not text
        return ""
    s = s.strip()
    return s if len(s) <= TEXT_LIMIT else s[: TEXT_LIMIT - 1] + "…"


def _frame(el) -> Rect | None:
    AS = _AS()
    pos, size = _attr(el, "AXPosition"), _attr(el, "AXSize")
    if pos is None or size is None:
        return None
    ok1, p = AS.AXValueGetValue(pos, AS.kAXValueCGPointType, None)
    ok2, s = AS.AXValueGetValue(size, AS.kAXValueCGSizeType, None)
    if not (ok1 and ok2):
        return None
    return Rect(float(p.x), float(p.y), float(s.width), float(s.height))


def _bool(v) -> bool | None:
    return None if v is None else bool(v)


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


@dataclass
class AppInfo:
    name: str
    bundle_id: str
    pid: int


def frontmost_app() -> AppInfo:
    if IS_WINDOWS:
        from .platform import win_uia

        return win_uia.frontmost_app()
    import AppKit

    a = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    return AppInfo(str(a.localizedName()), str(a.bundleIdentifier() or ""), int(a.processIdentifier()))


def find_app(bundle_or_name: str) -> AppInfo:
    if IS_WINDOWS:
        from .platform import win_uia

        return win_uia.find_app(bundle_or_name)
    import AppKit

    for a in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
        if bundle_or_name in (a.bundleIdentifier(), a.localizedName()):
            return AppInfo(str(a.localizedName()), str(a.bundleIdentifier() or ""), int(a.processIdentifier()))
    raise LookupError(f"no running app matches {bundle_or_name!r}")


def focused_window_frame() -> Rect | None:
    if IS_WINDOWS:
        from .platform import win_uia

        return win_uia.focused_window_frame()
    AS = _AS()
    app = AS.AXUIElementCreateApplication(frontmost_app().pid)
    win = _attr(app, "AXFocusedWindow")
    return _frame(win) if win is not None else None


def app_tree(
    app: AppInfo | None = None,
    *,
    max_depth: int = 30,
    max_nodes: int = 3000,
    timeout: float = 1.0,
    focused_window_only: bool = False,
    include_menubar: bool = False,
) -> AppTree:
    """Read the AX tree of ``app`` (default: frontmost app)."""
    if IS_WINDOWS:
        from .platform import win_uia

        return win_uia.app_tree(app, max_depth=max_depth, max_nodes=max_nodes, timeout=timeout,
                                focused_window_only=focused_window_only, include_menubar=include_menubar)
    AS = _AS()
    if not AS.AXIsProcessTrusted():
        raise AccessibilityError("Accessibility permission missing for this process")
    app = app or frontmost_app()
    root = AS.AXUIElementCreateApplication(app.pid)
    AS.AXUIElementSetMessagingTimeout(root, timeout)

    if focused_window_only:
        w = _attr(root, "AXFocusedWindow")
        windows = [w] if w is not None else []
    else:
        windows = list(_attr(root, "AXWindows") or [])
    if not windows and not focused_window_only:
        # Window-less apps (Dock, menu-bar extras) hang their UI off the app element.
        windows = [c for c in (_attr(root, "AXChildren") or []) if _text(_attr(c, "AXRole")) != "AXMenuBar"]
    if include_menubar:
        mb = _attr(root, "AXMenuBar")
        if mb is not None:
            windows.append(mb)

    counter = itertools.count(1)
    state = {"n": 0, "truncated": False}

    def build(el, depth: int) -> UIElement:
        state["n"] += 1
        role = _text(_attr(el, "AXRole")) or "AXUnknown"
        subrole = _text(_attr(el, "AXSubrole"))
        secure = subrole == "AXSecureTextField"
        node = UIElement(
            id=next(counter),
            role=role,
            subrole=subrole,
            title=_text(_attr(el, "AXTitle")),
            value="" if secure else _text(_attr(el, "AXValue")),
            description=_text(_attr(el, "AXDescription")),
            identifier=_text(_attr(el, "AXIdentifier")),
            enabled=_bool(_attr(el, "AXEnabled")),
            focused=_bool(_attr(el, "AXFocused")),
            frame=_frame(el),
            depth=depth,
            ref=el,
        )
        if depth >= max_depth:
            return node
        for child in _attr(el, "AXChildren") or []:
            if state["n"] >= max_nodes:
                state["truncated"] = True
                break
            node.children.append(build(child, depth + 1))
        return node

    trees = [build(w, 0) for w in windows]
    return AppTree(app.name, app.bundle_id, app.pid, trees, state["truncated"])


def press(element: UIElement) -> bool:
    """Perform AXPress on an element (no cursor movement). Returns success."""
    if IS_WINDOWS:
        from .platform import win_uia

        return win_uia.press(element)
    AS = _AS()
    return AS.AXUIElementPerformAction(element.ref, "AXPress") == 0
