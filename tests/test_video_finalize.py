"""Transcode job settings and poster-frame selection."""
import io

from PIL import Image

from app.integrations.mediaconvert import FRAME_CAPTURE_COUNT, MAX_DIMENSION, _job_settings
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


# --- job settings ---------------------------------------------------------

def test_the_job_applies_container_rotation():
    """Phones store portrait as landscape frames plus a rotation matrix. Ignoring it, which is
    MediaConvert's default, puts every portrait clip on its side."""
    settings = _job_settings("s3://in/clip.mp4", "posts/1/tok/v1", 30.0)
    assert settings["Inputs"][0]["VideoSelector"]["Rotate"] == "AUTO"


def test_both_outputs_cap_the_longest_side_without_padding():
    settings = _job_settings("s3://in/clip.mp4", "posts/1/tok/v1", 30.0)
    for group in settings["OutputGroups"]:
        video = group["Outputs"][0]["VideoDescription"]
        assert video["Width"] == video["Height"] == MAX_DIMENSION, group["Name"]
        # DEFAULT would pillarbox a portrait clip into a landscape frame.
        assert video["ScalingBehavior"] == "FIT_NO_UPSCALE", group["Name"]


def test_frames_are_spread_across_the_clip():
    settings = _job_settings("s3://in/clip.mp4", "posts/1/tok/v1", 60.0)
    frames = next(g for g in settings["OutputGroups"] if g["Name"] == "frames")
    capture = frames["Outputs"][0]["VideoDescription"]["CodecSettings"]["FrameCaptureSettings"]
    assert capture["MaxCaptures"] == FRAME_CAPTURE_COUNT
    assert capture["FramerateDenominator"] == 6  # one every 6s over a 60s clip


def test_dm_video_is_exempt_from_frame_moderation():
    """DM photos are not scanned, so DM video must not be either - and the takedown path
    tombstones a post, which a message is not."""
    import inspect
    from app.workers import video_tasks

    source = inspect.getsource(video_tasks._finalize)
    assert 'prefix.startswith("dm/")' in source
