#!/usr/bin/env python
"""
Print the colors picked for given album barcodes (nothing written to the DB) -
handy for eyeballing the color algorithm on specific covers.

    python scripts/run_cover_barcodes.py 602567438649 825646183255
    python scripts/run_cover_barcodes.py --file barcodes.txt
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.config import settings  # noqa: E402
from app.core.database import mirror_session_factory  # noqa: E402
from app.imports.musicbrainz import mirror_queries as mq  # noqa: E402
from app.imports.musicbrainz.covers import CoverUploadError, upload_release_group_cover  # noqa: E402
from app.utils.colors import process_album_colors  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("run_cover_barcodes")

_BG_FIELDS = ("primary_color_light", "primary_color_dark", "secondary_color_light", "secondary_color_dark")

_RESET = "\x1b[0m"


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _bg(hex_color: str) -> str:
    r, g, b = _rgb(hex_color)
    return f"\x1b[48;2;{r};{g};{b}m"


def _fg(hex_color: str) -> str:
    r, g, b = _rgb(hex_color)
    return f"\x1b[38;2;{r};{g};{b}m"


def _raw_swatches(raw_colors: list) -> str:
    """A row of solid blocks, one per Cloudinary color, most-dominant first."""
    cells = "".join(f"{_bg(row[0])}     {_RESET}" for row in raw_colors)
    return f"    raw   {cells}  {[ [row[0], row[1]] for row in raw_colors ]}"


def _format_colors(colors: dict[str, str]) -> str:
    """
    One rendered bar per background: the background painted in its own color,
    with the sample text drawn in the text color and stars in the star color,
    followed by the hex values.
    """
    lines = []
    for f in _BG_FIELDS:
        bg, text, star = colors[f], colors[f + "_text"], colors[f + "_star"]
        bar = (
            f"{_bg(bg)}{_fg(text)}  Sample text  "
            f"{_fg(star)}★★★★★  {_RESET}"
        )
        lines.append(f"    {f:<22} {bar}  bg={bg} text={text} star={star}")
    return "\n".join(lines)


def _read_barcodes(argv: list[str]) -> list[str]:
    if len(argv) >= 2 and argv[0] == "--file":
        with open(argv[1]) as fh:
            return [line.strip() for line in fh if line.strip()]
    return [a.strip() for a in argv if a.strip()]


async def main(barcodes: list[str]) -> None:
    if not settings.CLOUDINARY_CLOUD_NAME:
        log.error("CLOUDINARY_CLOUD_NAME is empty - set the three CLOUDINARY_* vars in .env first.")
        return
    if not barcodes:
        log.error("No barcodes given. Pass them as args, or use --file <path>.")
        return

    # Resolve barcodes -> release groups via the mirror.
    factory = mirror_session_factory()
    async with factory() as mdb:
        rows = await mq.fetch_release_groups_by_barcode(mdb, barcodes)

    # First release group per barcode (a barcode can appear on more than one).
    by_barcode: dict[str, dict] = {}
    for r in rows:
        by_barcode.setdefault(r["barcode"], r)

    for barcode in barcodes:
        match = by_barcode.get(barcode)
        if match is None:
            log.warning("[%s] no release with this barcode in the mirror", barcode)
            continue

        rg_mbid = match["rg_gid"]
        try:
            result = await upload_release_group_cover(rg_mbid)
        except CoverUploadError as exc:
            log.warning("[%s] %s\n    rg=%s\n    -> transient error: %s",
                        barcode, match["rg_name"], rg_mbid, exc)
            continue
        if result is None:
            log.info("[%s] %s\n    rg=%s\n    -> no cover in Cover Art Archive (or non-retryable error)",
                     barcode, match["rg_name"], rg_mbid)
            continue

        cloudinary_url, raw_colors = result
        colors = process_album_colors(raw_colors)
        log.info(
            "[%s] %s\n    rg=%s\n    url=%s\n%s\n%s",
            barcode, match["rg_name"], rg_mbid, cloudinary_url,
            _raw_swatches(raw_colors),
            _format_colors(colors),
        )


if __name__ == "__main__":
    asyncio.run(main(_read_barcodes(sys.argv[1:])))
