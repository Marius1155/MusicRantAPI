"""Generate the fixed set of sized WebP renditions we serve for an image.

One master in, several bounded-size WebP files out, plus the dimensions and the 12 adaptive
colors the callers store on the row. Pure over bytes: no S3, no database, no config, so the
whole thing is testable with local fixtures.

The rung sets are per role rather than one global ladder - a 48dp avatar and a full-bleed
post photo do not have the same size problem. Sizes are the longest side in device pixels;
a rendition is never larger than the master, and the largest one generated is the ceiling
encoded in the object key (see MEDIA_S3_PLAN.md 3.3).
"""
from __future__ import annotations

import io
import logging
from dataclasses import dataclass

from PIL import Image, ImageOps

from app.utils.colors import colors_from_rgb_palette, process_album_colors

logger = logging.getLogger(__name__)

# Android hands us the gallery file untouched (MediaPicker.android.kt names everything .jpg
# regardless), so HEIF off a recent phone reaches us as-is. iOS re-encodes to JPEG first.
try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except ImportError:  # pragma: no cover - dependency is in requirements
    logger.warning("pillow-heif missing: HEIF/HEIC uploads will be rejected")

# What a phone or our own importers can send. Pillow would otherwise try every decoder it
# ships (PSD, TIFF, JPEG 2000, EPS, FITS...) on whatever bytes were uploaded, and those rarely
# used decoders are where its memory-safety bugs keep turning up.
ACCEPTED_FORMATS = ("JPEG", "PNG", "WEBP", "HEIF")

WEBP_QUALITY = 82
WEBP_METHOD = 4

# One ladder for every role, longest side in px. The client snaps a target size to this same
# list, so it never has to know which role a URL belongs to.
LADDER: tuple[int, ...] = (128, 256, 512, 1024, 2048)

# Per-role ceiling: the largest rung worth generating, whatever the master happens to be. An
# avatar is never displayed above ~252px, so a 2048px upload should not leave a 2048px file
# behind. Generation takes every rung at or below min(master, cap).
ROLE_MAX: dict[str, int] = {
    "cover": 1024,
    "artist": 1024,
    "avatar": 512,
    "banner": 2048,
    "post": 2048,
    "dm": 2048,
    "poster": 1024,
    "event": 1024,
}
# Roles whose original is re-derivable upstream (Cover Art Archive, Apple Music, a video
# frame), so the master is not kept after the renditions exist.
DERIVED_ROLES = frozenset({"cover", "artist", "event", "poster"})

MAX_PIXELS = 50_000_000        # a 2048x2048 upload is 4M; this is a decompression-bomb guard
MAX_ASPECT = 20.0


class ImageRejected(Exception):
    """The uploaded bytes are not an image we are willing to store."""


@dataclass(frozen=True)
class Rendition:
    width: int          # longest side requested, i.e. the rung
    data: bytes

    @property
    def filename(self) -> str:
        return f"w{self.width}.webp"


@dataclass(frozen=True)
class RenditionSet:
    renditions: list[Rendition]
    width: int          # of the master, after orientation
    height: int
    colors: dict[str, str]
    source_format: str  # PIL format of the master, e.g. JPEG/PNG/HEIF

    @property
    def ceiling(self) -> int:
        return self.renditions[-1].width


def rungs_for(role: str) -> tuple[int, ...]:
    """Every rung this role can have, ignoring the master."""
    try:
        cap = ROLE_MAX[role]
    except KeyError:
        raise ImageRejected(f"unknown role {role!r}") from None
    return tuple(r for r in LADDER if r <= cap)


def is_allowed_rendition(role: str, width: int) -> bool:
    """Guard for the regenerate-on-miss path: only rungs we would have generated."""
    return width in rungs_for(role) if role in ROLE_MAX else False


def _load(data: bytes, max_needed: int = 1 << 30) -> Image.Image:
    """Decode, reject what we will not store, normalize orientation and mode.

    The PIL format of the master is kept on `.format` of the returned image where possible;
    callers that need it read it before any transform drops it.
    """
    try:
        probe = Image.open(io.BytesIO(data), formats=ACCEPTED_FORMATS)
        probe.verify()                      # catches truncated/corrupt before we decode
        image = Image.open(io.BytesIO(data), formats=ACCEPTED_FORMATS)
    except Exception as exc:
        raise ImageRejected(f"not a decodable image: {exc}") from exc

    if getattr(image, "n_frames", 1) > 1:
        raise ImageRejected("animated images are not accepted")
    if image.width * image.height > MAX_PIXELS:
        raise ImageRejected(f"image too large: {image.width}x{image.height}")
    longest, shortest = max(image.size), min(image.size)
    if shortest == 0 or longest / shortest > MAX_ASPECT:
        raise ImageRejected(f"absurd aspect ratio: {image.width}x{image.height}")

    source_format = image.format or "JPEG"
    # Orientations 5-8 swap the axes, and the true size has to describe the image as it will
    # be seen, not as it is stored - it is what the client uses for placeholder aspect ratios.
    orientation = image.getexif().get(0x0112, 1)
    true_size = image.size[::-1] if orientation in (5, 6, 7, 8) else image.size
    # Decode a 48MP JPEG straight to full size and it is 140 MB of RAM on a 1 GB task. draft()
    # lets libjpeg downsample while decoding (1/2, 1/4, 1/8), so we only ever materialize
    # something near the size we are about to resize to. No-op for non-JPEG.
    if max(true_size) > max_needed:
        image.draft(None, (max_needed, max_needed))
    image = ImageOps.exif_transpose(image)  # phone photos are otherwise sideways
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
    image.format = source_format
    image.info["true_size"] = true_size
    return image


def _resized(image: Image.Image, rung: int) -> Image.Image:
    """Longest side bounded by rung, aspect preserved, never enlarged."""
    if max(image.size) <= rung:
        return image
    scale = rung / max(image.size)
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    return image.resize(size, Image.LANCZOS)


def _encode(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    # No exif/icc passed through: strips GPS and camera metadata off user uploads.
    image.save(buf, "WEBP", quality=WEBP_QUALITY, method=WEBP_METHOD)
    return buf.getvalue()


def _palette_colors(data: bytes) -> dict[str, str]:
    """The same ColourThief path used for YouTube thumbnails, so palettes stay consistent."""
    try:
        from colorthief import ColorThief

        palette = ColorThief(io.BytesIO(data)).get_palette(color_count=6, quality=10)
        return colors_from_rgb_palette(palette)
    except Exception as exc:
        logger.warning("color extraction failed: %s", exc)
        return process_album_colors([])


def generate(data: bytes, role: str) -> RenditionSet:
    """Master bytes -> the role's renditions, the master's dimensions, and the 12 colors."""
    rungs = rungs_for(role)
    image = _load(data, max_needed=rungs[-1])
    # Rung selection uses the master's real size, not the drafted one: a 3000px upload still
    # earns the 2048 rung even though it was decoded at 1500.
    true_width, true_height = image.info.get("true_size", image.size)
    longest = max(true_width, true_height)

    # Rungs at or below both the master and the role cap, and always at least one: a 90px
    # avatar still needs a file to serve, it just does not need four.
    wanted = [r for r in rungs if r <= longest] or [rungs[0]]
    renditions = [Rendition(width=r, data=_encode(_resized(image, r))) for r in wanted]

    smallest = min(renditions, key=lambda r: r.width)
    return RenditionSet(
        renditions=renditions,
        width=true_width,
        height=true_height,
        colors=_palette_colors(smallest.data),
        source_format=image.format or "JPEG",
    )


def render_one(data: bytes, role: str, width: int) -> bytes:
    """Single rendition, for the regenerate-on-miss path. Rung is validated by the caller."""
    if not is_allowed_rendition(role, width):
        raise ImageRejected(f"{width} is not a rung of role {role!r}")
    return _encode(_resized(_load(data, max_needed=width), width))
