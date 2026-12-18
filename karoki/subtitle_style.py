"""Bounded subtitle appearance settings, independent from acoustic timing."""

import math
import sys
from pathlib import Path
import re

FONTS = {
    "Arial Unicode MS": ("通用黑体", "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
    "Hiragino Sans GB": ("冬青黑体", "/System/Library/Fonts/Hiragino Sans GB.ttc"),
    "Songti SC": ("宋体", "/System/Library/Fonts/Supplemental/Songti.ttc"),
}
if sys.platform == "win32":
    directory = Path(__file__).resolve().parents[1] / "runtime/fonts"
    FONTS = {key: (label, str(directory / (name + "-Bold.otf"))) for key, label, name in (
        ("Arial Unicode MS", "Noto Sans SC", "NotoSansCJKsc"),
        ("Hiragino Sans GB", "Noto Sans JP", "NotoSansCJKjp"),
        ("Songti SC", "Noto Serif SC", "NotoSerifCJKsc"),
    )}

DEFAULT_STYLE = {"font_family": "Arial Unicode MS", "font_size": 68, "vertical_position": 840,
                 "primary_color": "FFFFFF", "highlight_color": "FFFF00", "ruby_scale": .42,
                 "background_opacity": 30}


def validate_style(value: dict) -> dict:
    if not isinstance(value, dict) or set(value) - DEFAULT_STYLE.keys():
        raise ValueError("Unknown subtitle appearance setting")
    style = DEFAULT_STYLE | value
    if not isinstance(style["font_family"], str) or style["font_family"] not in FONTS:
        raise ValueError("Unsupported subtitle font")
    for field, lower, upper in (("font_size", 48, 120), ("vertical_position", 300, 900), ("background_opacity", 0, 100)):
        if type(style[field]) is not int or not lower <= style[field] <= upper:
            raise ValueError("Subtitle size or position is outside its display bounds")
    for field in ("primary_color", "highlight_color"):
        if not isinstance(style[field], str) or not re.fullmatch(r"[A-Fa-f0-9]{6}", style[field]):
            raise ValueError("Subtitle color must be a six-digit RGB value")
        style[field] = style[field].upper()
    scale = style["ruby_scale"]
    if type(scale) not in (int, float) or not math.isfinite(scale) or not .2 <= scale <= .8:
        raise ValueError("Ruby scale is outside its display bounds")
    return style


def font_path(family: str) -> str:
    return FONTS[family][1]


def available_fonts() -> list[dict]:
    return [{"id": family, "label": label} for family, (label, path) in FONTS.items() if Path(path).is_file()]


def ass_color(rgb: str) -> str:
    return "&H00" + rgb[4:6] + rgb[2:4] + rgb[:2] + "&"


def ktv_row_center(lane: int, left_extent: float, right_extent: float | None = None) -> float:
    """Center the two slots at 40/60 percent, keeping their full footprints inside."""
    right_extent = left_extent if right_extent is None else right_extent
    # Preserve the existing safe area where the fitted footprint permits it.
    # A nearly full-width row can consume this padding rather than be clipped.
    margin = min(100, max(0, (1920 - left_extent - right_extent) / 2))
    target = 1920 * (.4 if lane == 0 else .6)
    return min(1920 - margin - right_extent, max(margin + left_extent, target))


def ktv_row_positions(size: int, vertical_position: int, *, ruby_size: int = 0,
                      original_size: int = 0) -> tuple[int, int]:
    """Keep two equally sized body rows and their annotations inside the canvas."""
    gap = max(105, math.ceil(size * 1.55))
    if ruby_size:
        gap = max(gap, math.ceil(size * 1.1 + ruby_size * 1.4 + 16))
    if original_size:
        gap = max(gap, math.ceil(size + original_size + 24))
    bottom_extent = size / 2 + (original_size + 12 if original_size else 0)
    lower_limit = math.floor(1080 - bottom_extent - 12)
    upper = min(vertical_position, lower_limit - gap)
    return upper, upper + gap
