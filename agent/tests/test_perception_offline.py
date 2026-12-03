"""Overlay drawing + AX tree reading, without touching the real screen or AX API."""

from types import SimpleNamespace

from PIL import Image

from jarvis_agent import accessibility as ax
from jarvis_agent.debug_overlay import COLORS, draw_overlay
from jarvis_agent.geometry import Display, Frame, Rect


def el(id, role, frame, **kw):
    return ax.UIElement(id=id, role=role, frame=frame, **kw)


# ---- overlay is pixel-exact ---------------------------------------------- #


def test_overlay_box_lands_on_exact_pixels_negative_display():
    region = Rect(-1920, -300, 1920, 1080)
    frame = Frame(region, 960, 540)  # 0.5 image px per point
    img = Image.new("RGB", (960, 540), (0, 0, 0))
    button = el(1, "AXButton", Rect(-1820, -200, 200, 100), title="OK")  # -> image (50,50)-(150,100)
    out = draw_overlay(img, frame, [button])
    green = COLORS["button"]
    assert out.getpixel((50, 80)) == green  # left edge
    assert out.getpixel((149, 80)) == green  # right edge
    assert out.getpixel((100, 99)) == green  # bottom edge
    assert out.getpixel((100, 80)) == (0, 0, 0)  # inside untouched
    assert out.getpixel((48, 80)) == (0, 0, 0)  # just outside untouched


def test_overlay_retina_scale_and_cursor():
    region = Rect(0, 0, 1470, 956)
    frame = Frame(region, 2940, 1912)
    img = Image.new("RGB", (2940, 1912), (0, 0, 0))
    field = el(2, "AXTextField", Rect(100, 200, 300, 24))  # -> (200,400)-(800,448)
    out = draw_overlay(img, frame, [field], cursor=(735, 478))
    blue = COLORS["text"]
    assert out.getpixel((200, 430)) == blue
    assert out.getpixel((799, 430)) == blue
    # cursor crosshair centred at image (1470, 956)
    assert out.getpixel((1470 + 30, 956)) != (0, 0, 0)
    assert out.getpixel((1470, 956 + 30)) != (0, 0, 0)


def test_overlay_draws_display_borders_and_warning():
    disp = Display(2, 1, Rect(-1920, -300, 1920, 1080), 1920, 1080)
    frame = Frame(disp.bounds, 1920, 1080)
    img = Image.new("RGB", (1920, 1080), (0, 0, 0))
    out = draw_overlay(img, frame, [], displays=[disp], warning="NO PERMISSION")
    assert out.getpixel((0, 540)) != (0, 0, 0)  # left border
    assert out.getpixel((5, 5))[0] > 150  # red banner


# ---- AX tree through a fake ApplicationServices ------------------------- #


class FakeAS:
    kAXValueCGPointType = 1
    kAXValueCGSizeType = 2

    def __init__(self, nodes, trusted=True):
        self.nodes = nodes
        self.trusted = trusted

    def AXIsProcessTrusted(self):
        return self.trusted

    def AXUIElementCreateApplication(self, pid):
        return "app"

    def AXUIElementSetMessagingTimeout(self, el, t):
        pass

    def AXUIElementCopyAttributeValue(self, el, name, _):
        node = self.nodes[el]
        if name in node:
            return (0, node[name])
        return (-25205, None)  # kAXErrorAttributeUnsupported

    def AXValueGetValue(self, v, kind, _):
        if kind == self.kAXValueCGPointType:
            return (True, SimpleNamespace(x=v[0], y=v[1]))
        return (True, SimpleNamespace(width=v[0], height=v[1]))


def fake_tree():
    return {
        "app": {"AXWindows": ["win"], "AXFocusedWindow": "win"},
        "win": {
            "AXRole": "AXWindow", "AXTitle": "Untitled", "AXPosition": (-1800, -250),
            "AXSize": (800, 600), "AXChildren": ["btn", "pw", "txt"],
        },
        "btn": {"AXRole": "AXButton", "AXTitle": "Save", "AXPosition": (-1700, -150),
                "AXSize": (80, 24), "AXEnabled": True},
        "pw": {"AXRole": "AXTextField", "AXSubrole": "AXSecureTextField",
               "AXValue": "hunter2", "AXPosition": (-1700, -100), "AXSize": (200, 24), "AXFocused": True},
        "txt": {"AXRole": "AXStaticText", "AXValue": "x" * 500, "AXPosition": (-1700, -60), "AXSize": (300, 20)},
    }


def test_app_tree_reads_frames_and_hides_passwords(monkeypatch):
    fake = FakeAS(fake_tree())
    monkeypatch.setattr(ax, "_AS", lambda: fake)
    tree = ax.app_tree(ax.AppInfo("Demo", "com.example.demo", 42))
    els = list(tree.elements())
    assert [e.role for e in els] == ["AXWindow", "AXButton", "AXTextField", "AXStaticText"]
    btn = els[1]
    assert btn.title == "Save" and btn.frame == Rect(-1700, -150, 80, 24)
    assert btn.frame.center == (-1660, -138)
    pw = els[2]
    assert pw.value == "" and pw.focused  # password never read
    assert len(els[3].value) == ax.TEXT_LIMIT  # long text truncated
    assert tree.find(2) is btn
    out = tree.outline(actionable_only=True)
    assert '#2 Button "Save" [-1700,-150 80x24]' in out
    assert "hunter2" not in out and "hunter2" not in str(tree.to_dict())


def test_app_tree_respects_max_nodes(monkeypatch):
    fake = FakeAS(fake_tree())
    monkeypatch.setattr(ax, "_AS", lambda: fake)
    tree = ax.app_tree(ax.AppInfo("Demo", "x", 1), max_nodes=2)
    assert tree.truncated and len(list(tree.elements())) == 2


def test_app_tree_without_permission(monkeypatch):
    fake = FakeAS(fake_tree(), trusted=False)
    monkeypatch.setattr(ax, "_AS", lambda: fake)
    try:
        ax.app_tree(ax.AppInfo("Demo", "x", 1))
    except ax.AccessibilityError as e:
        assert "Accessibility" in str(e)
    else:
        raise AssertionError("expected AccessibilityError")


def test_windowless_app_uses_app_children(monkeypatch):
    nodes = {
        "app": {"AXChildren": ["list", "mb"], "AXMenuBar": "mb"},
        "list": {"AXRole": "AXList", "AXChildren": ["icon"]},
        "icon": {"AXRole": "AXDockItem", "AXTitle": "Safari", "AXPosition": (100, 900), "AXSize": (48, 48)},
        "mb": {"AXRole": "AXMenuBar", "AXChildren": []},
    }
    fake = FakeAS(nodes)
    monkeypatch.setattr(ax, "_AS", lambda: fake)
    tree = ax.app_tree(ax.AppInfo("Dock", "com.apple.dock", 1))
    assert [e.role for e in tree.elements()] == ["AXList", "AXDockItem"]
    tree = ax.app_tree(ax.AppInfo("Dock", "com.apple.dock", 1), include_menubar=True)
    assert [e.role for e in tree.elements()][-1] == "AXMenuBar"
