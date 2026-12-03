"""Windows UI Automation tree, mapped onto the same ``UIElement`` / ``AppTree`` model
as the macOS AX tree (roles are translated to AX names so prompts, tools and the
debug overlay work unchanged).

UNTESTED ON REAL HARDWARE at the time of writing. Uses the ``uiautomation``
package (pip: uiautomation), which wraps the UIA COM API.
"""

from __future__ import annotations

import itertools
import time

from ..accessibility import AppInfo, AppTree, UIElement
from ..geometry import Rect
from . import windows as w32

# UIA ControlTypeName -> AX-style role used everywhere else in Jarvis.
ROLE_MAP = {
    "ButtonControl": "AXButton",
    "SplitButtonControl": "AXMenuButton",
    "CheckBoxControl": "AXCheckBox",
    "RadioButtonControl": "AXRadioButton",
    "ComboBoxControl": "AXComboBox",
    "EditControl": "AXTextField",
    "DocumentControl": "AXTextArea",
    "TextControl": "AXStaticText",
    "HyperlinkControl": "AXLink",
    "MenuItemControl": "AXMenuItem",
    "MenuBarControl": "AXMenuBar",
    "MenuControl": "AXMenu",
    "TabItemControl": "AXTab",
    "TabControl": "AXTabGroup",
    "ListItemControl": "AXRow",
    "ListControl": "AXList",
    "TreeItemControl": "AXRow",
    "TreeControl": "AXOutline",
    "DataItemControl": "AXCell",
    "DataGridControl": "AXTable",
    "TableControl": "AXTable",
    "HeaderItemControl": "AXButton",
    "SliderControl": "AXSlider",
    "SpinnerControl": "AXIncrementor",
    "ImageControl": "AXImage",
    "WindowControl": "AXWindow",
    "PaneControl": "AXGroup",
    "GroupControl": "AXGroup",
    "ToolBarControl": "AXToolbar",
    "StatusBarControl": "AXGroup",
    "TitleBarControl": "AXGroup",
    "ScrollBarControl": "AXScrollBar",
    "ProgressBarControl": "AXProgressIndicator",
    "CustomControl": "AXGroup",
    "AppBarControl": "AXGroup",
    "ThumbControl": "AXGroup",
    "SeparatorControl": "AXSplitter",
    "SemanticZoomControl": "AXGroup",
    "ToolTipControl": "AXHelpTag",
    "CalendarControl": "AXGroup",
}

TEXT_LIMIT = 200


def map_role(control_type_name: str) -> str:
    return ROLE_MAP.get(control_type_name, "AX" + control_type_name.removesuffix("Control"))


def _auto():
    import uiautomation as auto

    return auto


def _text(v) -> str:
    s = "" if v is None else str(v)
    return s if len(s) <= TEXT_LIMIT else s[:TEXT_LIMIT] + "…"


def _rect(c) -> Rect | None:
    try:
        r = c.BoundingRectangle
        if r is None or r.width() <= 0 or r.height() <= 0:
            return None
        return Rect(float(r.left), float(r.top), float(r.width()), float(r.height()))
    except Exception:
        return None


def _value(c) -> str:
    if getattr(c, "IsPassword", False):
        return ""
    try:
        vp = c.GetValuePattern()
        if vp:
            return _text(vp.Value)
    except Exception:
        pass
    try:
        tp = c.GetTogglePattern()
        if tp:
            return {0: "off", 1: "on", 2: "mixed"}.get(int(tp.ToggleState), "")
    except Exception:
        pass
    return ""


def app_info_for_hwnd(hwnd: int) -> AppInfo:
    pid = w32.window_pid(hwnd)
    name = w32.process_name(pid) or w32.window_text(hwnd)
    return AppInfo(name=name, bundle_id=w32.process_path(pid), pid=pid)


def frontmost_app() -> AppInfo:
    return app_info_for_hwnd(w32.foreground_window())


def find_app(name: str) -> AppInfo:
    low = name.lower().removesuffix(".exe")
    for hwnd, title, pid, _ in w32.top_windows():
        pname = w32.process_name(pid).lower()
        if low in (pname, title.lower()) or low in title.lower():
            return AppInfo(w32.process_name(pid) or title, w32.process_path(pid), pid)
    raise LookupError(f"no running app matches {name!r}")


def focused_window_frame() -> Rect | None:
    hwnd = w32.foreground_window()
    return w32.window_rect(hwnd) if hwnd else None


def app_tree(
    app: AppInfo | None = None,
    *,
    max_depth: int = 30,
    max_nodes: int = 3000,
    timeout: float = 2.0,
    focused_window_only: bool = False,
    include_menubar: bool = False,
) -> AppTree:
    auto = _auto()
    with auto.UIAutomationInitializerInThread():
        if app is None:
            hwnd = w32.foreground_window()
            app = app_info_for_hwnd(hwnd)
            hwnds = [hwnd] if hwnd else []
        else:
            hwnds = []
        if not focused_window_only:
            hwnds += [h for h, _, pid, _ in w32.top_windows() if pid == app.pid and h not in hwnds]

        counter = itertools.count(1)
        state = {"n": 0, "truncated": False}
        deadline = time.monotonic() + max(timeout, 0.5) * 4

        def build(c, depth: int) -> UIElement:
            state["n"] += 1
            role = map_role(getattr(c, "ControlTypeName", "") or "")
            if role == "AXTextField" and getattr(c, "IsPassword", False):
                subrole = "AXSecureTextField"
            else:
                subrole = _text(getattr(c, "ClassName", ""))
            node = UIElement(
                id=next(counter),
                role=role,
                subrole=subrole,
                title=_text(getattr(c, "Name", "")),
                value=_value(c),
                description=_text(getattr(c, "HelpText", "")),
                identifier=_text(getattr(c, "AutomationId", "")),
                enabled=bool(getattr(c, "IsEnabled", True)),
                focused=bool(getattr(c, "HasKeyboardFocus", False)),
                frame=_rect(c),
                depth=depth,
                ref=c,
            )
            if depth >= max_depth:
                return node
            try:
                kids = c.GetChildren()
            except Exception:
                kids = []
            for child in kids:
                if state["n"] >= max_nodes or time.monotonic() > deadline:
                    state["truncated"] = True
                    break
                if not include_menubar and getattr(child, "ControlTypeName", "") == "MenuBarControl" and depth == 0:
                    continue
                if getattr(child, "IsOffscreen", False) and depth > 0:
                    continue
                node.children.append(build(child, depth + 1))
            return node

        trees = []
        for h in hwnds:
            try:
                trees.append(build(auto.ControlFromHandle(h), 0))
            except Exception:
                continue
        return AppTree(app.name, app.bundle_id, app.pid, trees, state["truncated"])


def press(element: UIElement) -> bool:
    """Invoke / toggle / select / expand an element without moving the cursor."""
    auto = _auto()
    c = element.ref
    with auto.UIAutomationInitializerInThread():
        for getter, action in (
            ("GetInvokePattern", "Invoke"),
            ("GetTogglePattern", "Toggle"),
            ("GetSelectionItemPattern", "Select"),
            ("GetExpandCollapsePattern", "Expand"),
            ("GetLegacyIAccessiblePattern", "DoDefaultAction"),
        ):
            try:
                pat = getattr(c, getter)()
                if pat:
                    getattr(pat, action)()
                    return True
            except Exception:
                continue
    return False
