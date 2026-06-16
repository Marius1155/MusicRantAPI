"""Render an artist-photo enrichment result as ANSI color swatches for the terminal.

Uses 256-color codes (not 24-bit truecolor) so the blocks actually render on macOS
Terminal.app too. Each computed background is drawn as a solid block carrying its text
color and 5 stars in its star color; the raw Cloudinary palette is drawn as blocks too.
"""
from __future__ import annotations

_RESET = "\x1b[0m"
_BG_NAMES = (
    "primary_color_light", "primary_color_dark",
    "secondary_color_light", "secondary_color_dark",
)


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = (hex_color or "#000000").lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _ansi256(hex_color: str) -> int:
    """Nearest xterm-256 palette index for a hex color (grays + 6x6x6 cube)."""
    r, g, b = _rgb(hex_color)
    if r == g == b:
        if r < 8:
            return 16
        if r > 248:
            return 231
        return 232 + round((r - 8) / 247 * 23)
    return 16 + 36 * round(r / 255 * 5) + 6 * round(g / 255 * 5) + round(b / 255 * 5)


def _bg(hex_color: str) -> str:
    return f"\x1b[48;5;{_ansi256(hex_color)}m"


def _fg(hex_color: str) -> str:
    return f"\x1b[38;5;{_ansi256(hex_color)}m"


def _bg_line(name: str, colors: dict[str, str]) -> str:
    bg = colors.get(name, "")
    text = colors.get(f"{name}_text", "")
    star = colors.get(f"{name}_star", "")
    if not bg:
        return f"  {name:<24} (empty)"
    # one solid block in the background color: "Aa" in the text color, then 5 stars in
    # the star color - so you see both companions sitting on the background they're for.
    block = f"{_bg(bg)}{_fg(text)}  Aa  {_fg(star)}★★★★★  {_RESET}"
    return f"{block}  {name:<22}  bg {bg}  text {text}  star {star}"


def _palette_line(hex_color: str, weight) -> str:
    return f"{_bg(hex_color)}        {_RESET}  {hex_color}  {weight:>6}"


def render_artist_photo_report(artist_name: str, result) -> str:
    lines = [
        "",
        f"  Artist photo enrichment: {artist_name}  [{result.status}]",
        f"  Apple artwork URL : {result.apple_artwork_url or '-'}",
        f"  Cloudinary picture: {result.picture or '-'}",
        "",
        "  Chosen 12 colors (each background with its text 'Aa' and 5 stars on it):",
    ]
    for name in _BG_NAMES:
        lines.append("    " + _bg_line(name, result.processed_colors))

    if result.cloudinary_colors:
        lines += ["", "  Raw Cloudinary palette (swatch, hex, weight):"]
        for entry in result.cloudinary_colors:
            hex_color = entry[0] if entry else "#000000"
            weight = entry[1] if len(entry) > 1 else 0.0
            lines.append("    " + _palette_line(hex_color, weight))
    lines.append("")
    return "\n".join(lines)
