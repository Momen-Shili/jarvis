"""Draw accessibility frames, display borders and the cursor onto a screenshot.

If the coordinate mapping is exact, every box hugs its button / field / text
in the picture, on every display, at any downscale factor.
"""

from __future__ import annotations

from typing import Iterable, Sequence

from PIL import Image, ImageDraw, ImageFont

from .accessibility import UIElement
from .geometry import Display, Frame

COLORS = {
    "button": (52, 211, 153),  # green: buttons & clickable controls
    "text": (96, 165, 250),  # blue: text inputs
    "static": (161, 161, 170),  # grey: static text / images
    "window": (250, 204, 21),  # yellow: windows
    "other": (192, 132, 252),  # purple: containers
}
TEXT_ROLES = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"}
STATIC_ROLES = {"AXStaticText", "AXImage"}


def category(e: UIElement) -> str:
    if e.role == "AXWindow":
        return "window"
    if e.role in TEXT_ROLES:
        return "text"
    if e.role in STATIC_ROLES:
        return "static"
    if e.actionable:
        return "button"
    return "other"


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def draw_overlay(
    image: Image.Image,
    frame: Frame,
    elements: Iterable[UIElement],
    *,
    displays: Sequence[Display] = (),
    cursor: tuple[float, float] | None = None,
    header: str = "",
    warning: str = "",
    show_containers: bool = False,
) -> Image.Image:
    """Return a copy of ``image`` with element frames drawn in image coordinates."""
    out = image.convert("RGB").copy()
    d = ImageDraw.Draw(out, "RGBA")
    k = max(frame.sx, frame.sy)  # image pixels per point
    lw = max(1, round(1.5 * k))
    font = _font(max(9, round(10 * k)))

    # display borders (useful with --all-displays / negative coordinates)
    for disp in displays:
        r = frame.rect_to_image(disp.bounds)
        d.rectangle([r.x, r.y, r.x2 - 1, r.y2 - 1], outline=(250, 204, 21, 255), width=max(2, lw * 2))
        b = disp.bounds
        d.text(
            (r.x + 6 * k, r.y2 - 18 * k),
            f"display {disp.index} {disp.name}  origin=({b.x:g},{b.y:g}) {b.w:g}x{b.h:g}pt  scale={disp.scale_x:g}",
            fill=(250, 204, 21, 255),
            font=font,
        )

    # elements: draw big ones first so small labels end up on top
    els = [e for e in elements if e.frame and e.frame.w > 0 and e.frame.h > 0]
    els.sort(key=lambda e: -(e.frame.w * e.frame.h))  # type: ignore[union-attr]
    for e in els:
        cat = category(e)
        if cat == "other" and not show_containers:
            continue
        r = frame.rect_to_image(e.frame)  # type: ignore[arg-type]
        color = COLORS[cat]
        d.rectangle([r.x, r.y, r.x2 - 1, r.y2 - 1], outline=color + (255,), width=lw)
        if cat in ("button", "text", "window"):
            tag = f"#{e.id} {e.role.removeprefix('AX')}"
            tb = d.textbbox((r.x, r.y), tag, font=font)
            d.rectangle([tb[0] - 1, tb[1] - 1, tb[2] + 1, tb[3] + 1], fill=(0, 0, 0, 170))
            d.text((r.x, r.y), tag, fill=color + (255,), font=font)

    # cursor crosshair
    if cursor is not None:
        cx, cy = frame.global_to_image(*cursor)
        rad = 14 * k
        red = (239, 68, 68, 255)
        d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=red, width=lw)
        d.line([cx - rad * 1.6, cy, cx + rad * 1.6, cy], fill=red, width=lw)
        d.line([cx, cy - rad * 1.6, cx, cy + rad * 1.6], fill=red, width=lw)

    # header / warning banners
    y = 0
    for text, bg in ((warning, (185, 28, 28, 230)), (header, (0, 0, 0, 190))):
        if not text:
            continue
        tb = d.multiline_textbbox((8 * k, y + 6 * k), text, font=font)
        d.rectangle([0, y, out.width, tb[3] + 6 * k], fill=bg)
        d.multiline_text((8 * k, y + 6 * k), text, fill=(255, 255, 255, 255), font=font)
        y = tb[3] + 6 * k
    return out
