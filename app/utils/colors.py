"""Build the adaptive UI colors for an album cover from its dominant-colour palette."""
from __future__ import annotations

import colorsys


def _hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0


def _rgb_to_hex(r: float, g: float, b: float) -> str:
    return "#{:02x}{:02x}{:02x}".format(round(r * 255), round(g * 255), round(b * 255))


def _hex_to_hsl(hex_color: str) -> tuple[float, float, float]:
    r, g, b = _hex_to_rgb(hex_color)
    h, l, s = colorsys.rgb_to_hls(r, g, b)  # colorsys returns HLS order
    return h, s, l


def _hsl_to_hex(h: float, s: float, l: float) -> str:  # noqa: E741
    r, g, b = colorsys.hls_to_rgb(h, l, s)
    return _rgb_to_hex(r, g, b)


def _hue_distance(h1: float, h2: float) -> float:
    diff = abs(h1 - h2)
    return min(diff, 1.0 - diff)


_S_FLOOR = 0.08
_S_CAP_PRIMARY = 0.58      # primary fills a large area, keep it muted
_S_CAP_SECONDARY = 0.88    # secondary is an accent, keep it vivid
_HUE_SEP = 30.0 / 360.0
_L_NEAR_BLACK = 0.12
_L_NEAR_WHITE = 0.88
_LIGHT_L_MAX = 0.62        # dark enough to show on a white page
_DARK_L_MIN = 0.42         # light enough to show on a black page


def _is_colorful(hex_color: str) -> bool:
    _, s, _ = _hex_to_hsl(hex_color)
    return s > _S_FLOOR


def _suits_white(hex_color: str) -> bool:
    _, s, l = _hex_to_hsl(hex_color)
    return s > _S_FLOOR and _L_NEAR_BLACK < l <= _LIGHT_L_MAX


def _suits_black(hex_color: str) -> bool:
    _, s, l = _hex_to_hsl(hex_color)
    return s > _S_FLOOR and _DARK_L_MIN <= l < _L_NEAR_WHITE


def _select_pair(parsed: list[tuple[str, float]], suits) -> tuple[str, str]:
    """Pick a (primary, secondary) pair for one mode; secondary is hue-separated."""
    hexes = [hx for hx, _ in parsed]

    primary = next((hx for hx in hexes if suits(hx)), None)
    if primary is None:
        primary = next((hx for hx in hexes if _is_colorful(hx)), hexes[0])

    ph, _, _ = _hex_to_hsl(primary)
    secondary = next(
        (hx for hx in hexes
         if hx != primary and suits(hx) and _hue_distance(_hex_to_hsl(hx)[0], ph) >= _HUE_SEP),
        None,
    )
    if secondary is None:
        secondary = next((hx for hx in hexes if hx != primary and _is_colorful(hx)), None)
    if secondary is None:
        secondary = next((hx for hx in hexes if hx != primary), primary)

    return primary, secondary


def _finalize(hex_color: str, *, on_white: bool, s_cap: float) -> str:
    h, s, l = _hex_to_hsl(hex_color)
    s = min(s, s_cap)
    if on_white:
        l = min(l, _LIGHT_L_MAX)
    else:
        l = max(l, _DARK_L_MIN)
    return _hsl_to_hex(h, s, l)


_WHITE = "#ffffff"
_BLACK = "#000000"


def _relative_luminance(hex_color: str) -> float:
    r, g, b = _hex_to_rgb(hex_color)

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast_ratio(hex_a: str, hex_b: str) -> float:
    la, lb = _relative_luminance(hex_a), _relative_luminance(hex_b)
    lighter, darker = max(la, lb), min(la, lb)
    return (lighter + 0.05) / (darker + 0.05)


def _text_on(bg_hex: str) -> str:
    return _WHITE if _contrast_ratio(bg_hex, _WHITE) >= _contrast_ratio(bg_hex, _BLACK) else _BLACK


# yellow/gold shades tried in order for the star color
_STAR_YELLOWS = ("#ffcc00", "#ffd633", "#ffe066", "#e6b800", "#cc9a00", "#fff099", "#b8860b")
_MIN_STAR_CONTRAST = 3.0
_STAR_YELLOW_HUE = _hex_to_hsl("#ffcc00")[0]
_STAR_HUE_CLEARANCE = 40.0 / 360.0
_STAR_BG_SAT_FLOOR = 0.15


def _star_on(bg_hex: str) -> str:
    """A readable yellow for stars, or black/white if the bg is yellow or no yellow fits."""
    bh, bs, _ = _hex_to_hsl(bg_hex)
    bg_is_yellowish = bs > _STAR_BG_SAT_FLOOR and _hue_distance(bh, _STAR_YELLOW_HUE) < _STAR_HUE_CLEARANCE
    if not bg_is_yellowish:
        for candidate in _STAR_YELLOWS:
            if _contrast_ratio(bg_hex, candidate) >= _MIN_STAR_CONTRAST:
                return candidate
    return _text_on(bg_hex)


def companions_for(bg_hex: str) -> tuple[str, str]:
    """The recommended (text, star) companions for an arbitrary background color, used when
    a DEAFENING user picks a custom background and we auto-fill / suggest its companions."""
    return _text_on(bg_hex), _star_on(bg_hex)


_BG_FIELDS = ("primary_color_light", "primary_color_dark", "secondary_color_light", "secondary_color_dark")

# The 12 field names process_album_colors produces, in a stable order: each of the
# 4 backgrounds plus its _text and _star companion. Reused wherever these colors
# are stored/cleared (covers, profile pictures, banners).
COLOR_FIELDS: tuple[str, ...] = tuple(
    name for bg in _BG_FIELDS for name in (bg, f"{bg}_text", f"{bg}_star")
)


def _base_backgrounds(palette: list[list]) -> dict[str, str]:
    if not palette:
        return {
            "primary_color_light": "#2c3e50",
            "secondary_color_light": "#7f8c8d",
            "primary_color_dark": "#5dade2",
            "secondary_color_dark": "#aab7b8",
        }

    parsed: list[tuple[str, float]] = [(row[0], row[1]) for row in palette]
    primary_light, secondary_light = _select_pair(parsed, _suits_white)
    primary_dark, secondary_dark = _select_pair(parsed, _suits_black)
    return {
        "primary_color_light": _finalize(primary_light, on_white=True, s_cap=_S_CAP_PRIMARY),
        "secondary_color_light": _finalize(secondary_light, on_white=True, s_cap=_S_CAP_SECONDARY),
        "primary_color_dark": _finalize(primary_dark, on_white=False, s_cap=_S_CAP_PRIMARY),
        "secondary_color_dark": _finalize(secondary_dark, on_white=False, s_cap=_S_CAP_SECONDARY),
    }


def process_album_colors(palette: list[list]) -> dict[str, str]:
    """Return the 12 cover colors: 4 backgrounds, each with a text and a star companion."""
    backgrounds = _base_backgrounds(palette)
    result: dict[str, str] = {}
    for field in _BG_FIELDS:
        bg = backgrounds[field]
        result[field] = bg
        result[f"{field}_text"] = _text_on(bg)
        result[f"{field}_star"] = _star_on(bg)
    return result


def colors_from_rgb_palette(palette: list[tuple[int, int, int]]) -> dict[str, str]:
    """Same 12 colors from a dominance-ordered RGB palette (ColourThief). The selector only
    uses hue/lightness and list order, so a placeholder weight is fine."""
    weighted = [[_rgb_to_hex(r / 255.0, g / 255.0, b / 255.0), 0.0] for r, g, b in palette]
    return process_album_colors(weighted)


def palette_from_picks(primary: str, secondary: str) -> dict[str, str]:
    """The 12 COLOR_FIELDS from two hand-picked colors, the same in light and dark mode."""
    out: dict[str, str] = {}
    for bg in _BG_FIELDS:
        hex_ = (primary if bg.startswith("primary") else secondary).lower()
        text, star = companions_for(hex_)
        out[bg], out[f"{bg}_text"], out[f"{bg}_star"] = hex_, text, star
    return out
