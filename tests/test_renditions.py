"""Unit tests for the rendition generator (no S3, no DB, no network)."""
import io

import pytest
from PIL import Image

from app.services.renditions import (
    _load,
    ImageRejected,
    LADDER,
    ROLE_MAX,
    generate,
    is_allowed_rendition,
    render_one,
    rungs_for,
)
from app.utils.colors import COLOR_FIELDS


def _jpeg(width: int, height: int, **save_kwargs) -> bytes:
    image = Image.new("RGB", (width, height))
    for x in range(0, width, 4):
        for y in range(0, height, 4):
            image.putpixel((x, y), (x % 256, y % 256, 128))
    buf = io.BytesIO()
    image.save(buf, "JPEG", **save_kwargs)
    return buf.getvalue()


def _dims(data: bytes) -> tuple[int, int]:
    return Image.open(io.BytesIO(data)).size


# --- rung selection -------------------------------------------------------

def test_cover_master_gets_every_rung():
    result = generate(_jpeg(1200, 1200), "cover")
    assert [r.width for r in result.renditions] == [128, 256, 512, 1024]
    assert [r.filename for r in result.renditions] == [
        "w128.webp", "w256.webp", "w512.webp", "w1024.webp"
    ]
    assert result.ceiling == 1024


def test_rungs_above_the_master_are_not_generated():
    # A 600px master has no business producing a 1024 file.
    result = generate(_jpeg(600, 600), "cover")
    assert [r.width for r in result.renditions] == [128, 256, 512]
    assert result.ceiling == 512


def test_master_smaller_than_every_rung_still_yields_one_file():
    result = generate(_jpeg(90, 90), "avatar")
    assert [r.width for r in result.renditions] == [128]
    assert _dims(result.renditions[0].data) == (90, 90)  # named 128, never upscaled


def test_every_role_uses_the_shared_ladder_up_to_its_cap():
    assert LADDER == tuple(sorted(LADDER))
    for role, cap in ROLE_MAX.items():
        rungs = rungs_for(role)
        assert rungs == tuple(r for r in LADDER if r <= cap), role
        assert set(rungs) <= set(LADDER), role
    with pytest.raises(ImageRejected):
        rungs_for("nonsense")


def test_role_cap_beats_a_bigger_master():
    """A 2048px avatar upload must not leave a 2048px file behind."""
    result = generate(_jpeg(2048, 2048), "avatar")
    assert [r.width for r in result.renditions] == [128, 256, 512]
    assert result.ceiling == 512


# --- geometry -------------------------------------------------------------

def test_longest_side_is_bounded_and_aspect_preserved():
    result = generate(_jpeg(2000, 1000), "post")
    assert [r.width for r in result.renditions] == [128, 256, 512, 1024]
    for rendition in result.renditions:
        w, h = _dims(rendition.data)
        assert max(w, h) <= rendition.width
        assert w == pytest.approx(h * 2, abs=1)


def test_master_dimensions_are_reported():
    result = generate(_jpeg(1600, 900), "post")
    assert (result.width, result.height) == (1600, 900)


def test_smaller_rungs_are_smaller_files():
    result = generate(_jpeg(2048, 2048), "post")
    sizes = [len(r.data) for r in result.renditions]
    assert sizes == sorted(sizes)


# --- orientation and metadata ---------------------------------------------

def test_exif_orientation_is_applied():
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 CW; a portrait phone photo stored landscape
    data = _jpeg(800, 400, exif=exif)
    result = generate(data, "post")
    assert (result.width, result.height) == (400, 800)


def test_exif_is_stripped_from_output():
    exif = Image.Exif()
    exif[0x8825] = {}          # GPS block
    exif[0x010F] = "TestCam"   # Make
    result = generate(_jpeg(800, 800, exif=exif), "post")
    out = Image.open(io.BytesIO(result.renditions[0].data))
    assert not out.getexif()


# --- rejection ------------------------------------------------------------

def test_non_image_is_rejected():
    with pytest.raises(ImageRejected):
        generate(b"definitely not an image", "post")


def test_truncated_image_is_rejected():
    with pytest.raises(ImageRejected):
        generate(_jpeg(400, 400)[:120], "post")


def test_animated_image_is_rejected():
    frames = [Image.new("RGB", (64, 64), c) for c in ("red", "blue")]
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:])
    with pytest.raises(ImageRejected):
        generate(buf.getvalue(), "post")


def test_absurd_aspect_is_rejected():
    with pytest.raises(ImageRejected):
        generate(_jpeg(4000, 100), "post")


# --- colors ---------------------------------------------------------------

def test_all_twelve_colors_are_returned():
    result = generate(_jpeg(512, 512), "cover")
    assert set(result.colors) == set(COLOR_FIELDS)
    assert all(v.startswith("#") and len(v) == 7 for v in result.colors.values())


# --- the regenerate-on-miss path ------------------------------------------

def test_render_one_only_serves_real_rungs():
    master = _jpeg(1200, 1200)
    assert is_allowed_rendition("cover", 256)
    assert not is_allowed_rendition("cover", 384)
    assert max(_dims(render_one(master, "cover", 256))) == 256
    with pytest.raises(ImageRejected):
        render_one(master, "cover", 384)


# --- formats the clients actually produce ---------------------------------

def test_heif_upload_is_accepted():
    """Android sends the gallery file untouched, so a recent phone can hand us HEIF."""
    image = Image.new("RGB", (900, 600), (200, 80, 40))
    buf = io.BytesIO()
    image.save(buf, "HEIF", quality=80)
    result = generate(buf.getvalue(), "post")
    assert (result.width, result.height) == (900, 600)
    assert [r.width for r in result.renditions] == [128, 256, 512]


def test_png_with_alpha_is_accepted():
    image = Image.new("RGBA", (600, 600), (10, 120, 200, 128))
    buf = io.BytesIO()
    image.save(buf, "PNG")
    result = generate(buf.getvalue(), "avatar")
    assert [r.width for r in result.renditions] == [128, 256, 512]


def test_formats_no_phone_sends_are_refused():
    """A GIF or TIFF is a real image, but only the decoders we need get to parse uploads."""
    for fmt in ("GIF", "TIFF", "BMP"):
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), "red").save(buf, format=fmt)
        with pytest.raises(ImageRejected):
            _load(buf.getvalue())
