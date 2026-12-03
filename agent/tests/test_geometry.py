import random

import pytest

from jarvis_agent.geometry import (
    Display,
    Frame,
    Rect,
    clamp_to_displays,
    display_at,
    fit_size,
    nearest_display,
)

# This Mac: built-in Retina, 1470x956 pt backed by 2940x1912 px.
MAIN = Display(1, 0, Rect(0, 0, 1470, 956), 2940, 1912, is_main=True, name="Built-in")
# 1080p monitor at 1x, left of and above the main one -> negative coordinates.
LEFT = Display(2, 1, Rect(-1920, -300, 1920, 1080), 1920, 1080, name="Left 1080p")
# 4K monitor in "looks like 2560x1440" mode to the right: 2x but scaled-mode pixels.
RIGHT = Display(3, 2, Rect(1470, -200, 2560, 1440), 5120, 2880, name="Right 4K")
# A non-uniformly scaled mode (pixel aspect != point aspect).
ODD = Display(4, 3, Rect(0, 956, 1600, 900), 1920, 1200, name="Odd")
DISPLAYS = [MAIN, LEFT, RIGHT, ODD]


def approx(p, q, tol=1e-9):
    return abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) <= tol


# ---- displays ------------------------------------------------------------- #


def test_retina_scale():
    assert MAIN.scale_x == MAIN.scale_y == 2.0
    assert MAIN.point_to_pixel(735, 478) == (1470, 956)
    assert MAIN.pixel_to_point(2940, 1912) == (1470, 956)


def test_negative_origin_display_mapping():
    assert LEFT.scale_x == 1.0
    assert LEFT.point_to_pixel(-1920, -300) == (0, 0)
    assert LEFT.point_to_pixel(-1, 779) == (1919, 1079)
    assert LEFT.pixel_to_point(960, 540) == (-960, 240)


def test_non_uniform_scale():
    assert ODD.scale_x == 1.2 and ODD.scale_y == pytest.approx(1200 / 900)
    px = ODD.point_to_pixel(800, 956 + 450)
    assert approx(px, (960, 600))


@pytest.mark.parametrize("disp", DISPLAYS)
def test_point_pixel_roundtrip(disp):
    rng = random.Random(disp.id)
    for _ in range(200):
        x = rng.uniform(disp.bounds.x, disp.bounds.x2)
        y = rng.uniform(disp.bounds.y, disp.bounds.y2)
        assert approx(disp.pixel_to_point(*disp.point_to_pixel(x, y)), (x, y), 1e-6)


def test_display_at_edges_are_half_open():
    assert display_at(DISPLAYS, 0, 0) is MAIN
    assert display_at(DISPLAYS, -0.001, 0) is LEFT
    assert display_at(DISPLAYS, 1469.9, 10) is MAIN
    assert display_at(DISPLAYS, 1470, 10) is RIGHT  # right edge belongs to the next display
    assert display_at(DISPLAYS, -1920, -300) is LEFT
    assert display_at(DISPLAYS, -1921, 0) is None
    assert display_at(DISPLAYS, 100, 1000) is ODD


def test_nearest_display_for_gap_points():
    # below LEFT (ends at y=780) and left of ODD
    assert nearest_display(DISPLAYS, -50, 1200) in (LEFT, ODD)
    assert nearest_display(DISPLAYS, -50, 1700) is ODD
    assert nearest_display(DISPLAYS, -5000, 0) is LEFT


def test_clamp_to_displays():
    rects = [d.bounds for d in DISPLAYS]
    assert clamp_to_displays(rects, -1000, 0) == (-1000, 0)  # on a display: untouched
    assert clamp_to_displays(rects, -5000, -5000) == (-1920, -300)
    x, y = clamp_to_displays(rects, -50, 1700)
    assert display_at(DISPLAYS, x, y) is not None


# ---- frames (screenshot image <-> global points) ------------------------- #


def test_full_res_retina_frame():
    f = Frame(MAIN.bounds, 2940, 1912)
    assert f.sx == f.sy == 2.0
    assert f.image_to_global(1470, 956) == (735, 478)
    assert f.global_to_image(735, 478) == (1470, 956)
    assert f.pixel_center_to_global(0, 0) == (0.25, 0.25)


def test_downscaled_frame_uses_per_axis_scale():
    w, h = fit_size(2940, 1912, 1440)
    assert (w, h) == (1440, 936)  # 936.49 rounds -> aspect changes slightly
    f = Frame(MAIN.bounds, w, h)
    assert f.sx != f.sy
    # corners map exactly despite rounding
    assert approx(f.global_to_image(1470, 956), (1440, 936))
    assert approx(f.image_to_global(1440, 936), (1470, 956))


def test_frame_on_negative_display():
    f = Frame(LEFT.bounds, 960, 540)  # half resolution
    assert f.image_to_global(0, 0) == (-1920, -300)
    assert f.image_to_global(480, 270) == (-960, 240)
    assert f.global_to_image(-960, 240) == (480, 270)


def test_all_displays_union_frame():
    region = Rect.union(d.bounds for d in DISPLAYS)
    assert (region.x, region.y) == (-1920, -300)
    assert region.x2 == 1470 + 2560 and region.y2 == 956 + 900
    f = Frame(region, 1440, round(1440 * region.h / region.w))
    # a point on each display survives the round trip
    for d in DISPLAYS:
        cx, cy = d.bounds.center
        assert approx(f.image_to_global(*f.global_to_image(cx, cy)), (cx, cy), 1e-6)


@pytest.mark.parametrize("disp", DISPLAYS)
def test_image_global_roundtrip(disp):
    w, h = fit_size(disp.pixel_w, disp.pixel_h, 1280)
    f = Frame(disp.bounds, w, h)
    rng = random.Random(disp.id + 99)
    for _ in range(200):
        ix, iy = rng.uniform(0, w), rng.uniform(0, h)
        assert approx(f.global_to_image(*f.image_to_global(ix, iy)), (ix, iy), 1e-6)


def test_rect_to_image():
    f = Frame(LEFT.bounds, 960, 540)
    r = f.rect_to_image(Rect(-1820, -200, 200, 100))
    assert (r.x, r.y, r.w, r.h) == (50, 50, 100, 50)


# ---- model grid ----------------------------------------------------------- #


@pytest.mark.parametrize("disp", DISPLAYS)
def test_normalized_grid(disp):
    f = Frame(disp.bounds, *fit_size(disp.pixel_w, disp.pixel_h, 1440))
    b = disp.bounds
    assert approx(f.normalized_to_global(0, 0), (b.x, b.y))
    assert approx(f.normalized_to_global(500, 500), b.center)
    assert approx(f.normalized_to_global(1000, 1000), (b.x2, b.y2))
    assert approx(f.global_to_normalized(*b.center), (500, 500))
    # the grid is independent of downscaling
    f2 = f.resized(320, 200)
    assert approx(f2.normalized_to_global(123, 456), f.normalized_to_global(123, 456))


def test_fit_size_never_upscales():
    assert fit_size(800, 600, 1440) == (800, 600)
    assert fit_size(800, 600, None) == (800, 600)
    assert fit_size(1080, 1920, 960) == (540, 960)


def test_rect_ops():
    a, b = Rect(0, 0, 10, 10), Rect(5, 5, 10, 10)
    i = a.intersection(b)
    assert (i.x, i.y, i.w, i.h) == (5, 5, 5, 5)
    assert a.intersection(Rect(10, 0, 5, 5)) is None
    assert a.clamp(50, -3) == (9, 0)
