"""Coordinate spaces and the exact mappings between them. Pure math, no macOS calls.

Spaces (all "continuous": a pixel at index i covers [i, i+1)):

- **global points**: macOS global display space used by CGEvent, AX frames and
  CGDisplayBounds. Origin = top-left of the main display, y down. Secondary
  displays left of / above the main one have *negative* coordinates.
- **physical pixels**: a display's native backing pixels. pixels = points * scale
  (2.0 on Retina; can differ per display and per axis in scaled modes).
- **image pixels**: pixels of a captured screenshot after downscaling. A
  ``Frame`` records which global-point region an image shows and at what size.
- **normalized**: the model's grid, ``0..grid`` over the image (Gemini uses 0-999,
  i.e. grid=1000). Confirmed against the Gemini docs in milestone 3.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence

Point = tuple[float, float]


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def x2(self) -> float:
        return self.x + self.w

    @property
    def y2(self) -> float:
        return self.y + self.h

    @property
    def center(self) -> Point:
        return (self.x + self.w / 2, self.y + self.h / 2)

    def contains(self, x: float, y: float) -> bool:
        """Half-open: the right/bottom edge belongs to the next display."""
        return self.x <= x < self.x2 and self.y <= y < self.y2

    def clamp(self, x: float, y: float) -> Point:
        """Nearest point inside the rect (the last full point column/row is x2-1)."""
        return (min(max(x, self.x), self.x2 - 1), min(max(y, self.y), self.y2 - 1))

    def distance_to(self, x: float, y: float) -> float:
        dx = max(self.x - x, 0.0, x - (self.x2 - 1))
        dy = max(self.y - y, 0.0, y - (self.y2 - 1))
        return math.hypot(dx, dy)

    def intersection(self, other: "Rect") -> "Rect | None":
        x, y = max(self.x, other.x), max(self.y, other.y)
        x2, y2 = min(self.x2, other.x2), min(self.y2, other.y2)
        if x2 <= x or y2 <= y:
            return None
        return Rect(x, y, x2 - x, y2 - y)

    @staticmethod
    def union(rects: Iterable["Rect"]) -> "Rect":
        rs = list(rects)
        if not rs:
            raise ValueError("union of no rects")
        x, y = min(r.x for r in rs), min(r.y for r in rs)
        return Rect(x, y, max(r.x2 for r in rs) - x, max(r.y2 for r in rs) - y)


@dataclass(frozen=True)
class Display:
    id: int
    index: int  # 0 = main display, then CGGetActiveDisplayList order
    bounds: Rect  # global points
    pixel_w: int
    pixel_h: int
    is_main: bool = False
    name: str = ""

    @property
    def scale_x(self) -> float:
        return self.pixel_w / self.bounds.w

    @property
    def scale_y(self) -> float:
        return self.pixel_h / self.bounds.h

    def point_to_pixel(self, x: float, y: float) -> Point:
        """Global points -> physical pixels local to this display."""
        return ((x - self.bounds.x) * self.scale_x, (y - self.bounds.y) * self.scale_y)

    def pixel_to_point(self, px: float, py: float) -> Point:
        """Physical pixels local to this display -> global points."""
        return (self.bounds.x + px / self.scale_x, self.bounds.y + py / self.scale_y)


def display_at(displays: Sequence[Display], x: float, y: float) -> Display | None:
    for d in displays:
        if d.bounds.contains(x, y):
            return d
    return None


def nearest_display(displays: Sequence[Display], x: float, y: float) -> Display:
    if not displays:
        raise ValueError("no displays")
    return display_at(displays, x, y) or min(displays, key=lambda d: d.bounds.distance_to(x, y))


def clamp_to_displays(rects: Sequence[Rect], x: float, y: float) -> Point:
    """Keep a point on *some* screen. Points in gaps between displays snap to the nearest one."""
    for r in rects:
        if r.contains(x, y):
            return (x, y)
    return min(rects, key=lambda r: r.distance_to(x, y)).clamp(x, y)


@dataclass(frozen=True)
class Frame:
    """An image of ``region`` (global points) stored at ``image_w`` x ``image_h`` pixels."""

    region: Rect
    image_w: int
    image_h: int

    @property
    def sx(self) -> float:  # image pixels per point
        return self.image_w / self.region.w

    @property
    def sy(self) -> float:
        return self.image_h / self.region.h

    def image_to_global(self, ix: float, iy: float) -> Point:
        return (self.region.x + ix / self.sx, self.region.y + iy / self.sy)

    def global_to_image(self, x: float, y: float) -> Point:
        return ((x - self.region.x) * self.sx, (y - self.region.y) * self.sy)

    def rect_to_image(self, r: Rect) -> Rect:
        x, y = self.global_to_image(r.x, r.y)
        return Rect(x, y, r.w * self.sx, r.h * self.sy)

    def pixel_center_to_global(self, ix: int, iy: int) -> Point:
        """Integer image pixel -> global point at that pixel's centre."""
        return self.image_to_global(ix + 0.5, iy + 0.5)

    def normalized_to_global(self, nx: float, ny: float, grid: int = 1000) -> Point:
        return (self.region.x + nx / grid * self.region.w, self.region.y + ny / grid * self.region.h)

    def global_to_normalized(self, x: float, y: float, grid: int = 1000) -> Point:
        return ((x - self.region.x) / self.region.w * grid, (y - self.region.y) / self.region.h * grid)

    def resized(self, image_w: int, image_h: int) -> "Frame":
        return Frame(self.region, image_w, image_h)


def fit_size(w: int, h: int, max_long_side: int | None) -> tuple[int, int]:
    """Downscale (never upscale) so the long side is at most ``max_long_side``."""
    if not max_long_side or max(w, h) <= max_long_side:
        return (w, h)
    k = max_long_side / max(w, h)
    return (max(1, round(w * k)), max(1, round(h * k)))
