"""Poster-frame selection for a finished transcode."""
import io

from PIL import Image

from app.workers.video_tasks import _best_frame


def _frame(fill) -> bytes:
    buf = io.BytesIO()
    image = Image.new("RGB", (320, 180), (0, 0, 0))
    if fill:
        for x in range(0, 320, 3):
            for y in range(0, 180, 3):
                image.putpixel((x, y), (x % 256, y % 256, 200))
    image.save(buf, "JPEG")
    return buf.getvalue()


def test_a_black_opening_frame_is_not_the_poster():
    """Clips routinely open on black or a fade, which is why frame zero is a bad default."""
    frames = [("f0", _frame(False)), ("f1", _frame(False)), ("f2", _frame(True))]
    assert _best_frame(frames) == frames[2][1]


def test_no_frames_means_no_poster():
    assert _best_frame([]) is None


def test_unreadable_frames_fall_back_to_the_first():
    frames = [("f0", b"not an image"), ("f1", b"also not an image")]
    assert _best_frame(frames) == frames[0][1]
