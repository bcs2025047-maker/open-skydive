from PIL import Image
from src.grounding.som import (
    UIElement,
    build_prompt_catalog,
    deduplicate_candidates,
    render_som_overlay,
)


def test_deduplicate_overlapping_centers():
    candidates = [
        ("ButtonControl", "Save", (100, 100, 180, 130)),
        ("ButtonControl", "Save Inner", (102, 101, 178, 129)),  # Same center
        ("EditControl", "Search", (200, 100, 400, 130)),
    ]
    result = deduplicate_candidates(candidates, center_tolerance=10)
    assert len(result) == 2
    assert result[0][1] == "Save"
    assert result[1][1] == "Search"


def test_build_prompt_catalog_formatting():
    elements = {
        1: UIElement(1, "ButtonControl", "Submit", (10, 10, 90, 40), (50, 25)),
        2: UIElement(2, "EditControl", "", (10, 50, 200, 80), (105, 65)),
    }
    catalog = build_prompt_catalog(elements)
    assert "[1] Button: Submit" in catalog
    assert "[2] Edit: (unlabeled)" in catalog


def test_render_som_overlay_scales_without_mutating_real_coords():
    # Simulated 2000x1000 window downscaled to 1000x500 image
    base = Image.new("RGB", (1000, 500), color=(255, 255, 255))
    win_rect = (100, 50, 2100, 1050)
    el = UIElement(1, "ButtonControl", "OK", (300, 150, 500, 250), (400, 200))

    rendered = render_som_overlay(base, win_rect, {1: el})
    assert rendered.size == (1000, 500)
    # Real click center must stay untouched in desktop coordinates
    assert el.center == (400, 200)
    # Drawn border pixel at scaled x1=100, y1=50 should no longer be pure white
    assert rendered.getpixel((100, 50)) != (255, 255, 255)