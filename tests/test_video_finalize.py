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


def test_transcode_stops_one_second_past_the_limit():
    settings = _job_settings("s3://in/clip.mp4", "posts/1/tok/v1", 60.0)
    assert settings["Inputs"][0]["InputClippings"] == [{"EndTimecode": "00:01:01:00"}]


def test_job_state_reads_the_output_duration(monkeypatch):
    import asyncio
    from app.integrations import mediaconvert

    class Client:
        def get_job(self, Id):
            return {"Job": {"Status": "COMPLETE", "OutputGroupDetails": [
                {"OutputDetails": [{"DurationInMs": 61000}]}, {"OutputDetails": [{}]}]}}

    monkeypatch.setattr(mediaconvert, "_mediaconvert", lambda: Client())
    assert asyncio.run(mediaconvert.job_state("j")) == ("COMPLETE", None, 61000)


def _finalize_with(monkeypatch, *, prefix="posts/7/tok", duration=30000, verdict="ok"):
    """Run _finalize with every outside call faked; returns the ordered list of what it did."""
    import asyncio
    from types import SimpleNamespace
    from app.workers import video_tasks

    steps = []

    async def job_state(job_id):
        return "COMPLETE", None, duration

    async def noop(*a, **k):
        return None

    async def locate(prefix, version):
        return f"{prefix}/v1/clip_720p.mp4"

    async def frames(prefix, version):
        return [("f0", b"x")]

    async def judge(fr):
        steps.append(f"moderated:{verdict}")
        return verdict

    async def mark(prefix, status, **fields):
        steps.append(f"mark:{status}")

    async def take_down(prefix, notify=True):
        steps.append(f"take_down:notify={notify}")

    async def record(prefix, url):
        steps.append("video_url_set")

    async def poster(prefix, version, fr):
        steps.append("poster")

    monkeypatch.setattr(video_tasks.mediaconvert, "job_state", job_state)
    monkeypatch.setattr(video_tasks, "_locate_mp4", locate)
    monkeypatch.setattr(video_tasks, "_read_frames", frames)
    monkeypatch.setattr(video_tasks, "_frames_verdict", judge)
    monkeypatch.setattr(video_tasks.video_jobs, "mark", mark)
    monkeypatch.setattr(video_tasks, "_take_down", take_down)
    monkeypatch.setattr(video_tasks, "_record_video", record)
    monkeypatch.setattr(video_tasks, "_make_poster", poster)
    monkeypatch.setattr(video_tasks, "_alert_moderation_down", noop)
    for name in ("finalize_object", "delete_prefix", "delete_upload"):
        monkeypatch.setattr(video_tasks.s3_media, name, noop)
    asyncio.run(video_tasks._finalize(SimpleNamespace(request=SimpleNamespace(retries=0)), "j", prefix, 1, 7))
    return steps


def test_a_post_video_is_ready_only_after_it_passed(monkeypatch):
    assert _finalize_with(monkeypatch) == ["moderated:ok", "poster", "video_url_set", "mark:ready"]


def test_rejected_and_unchecked_videos_never_become_ready(monkeypatch):
    assert _finalize_with(monkeypatch, verdict="rejected") == [
        "moderated:rejected", "mark:rejected", "take_down:notify=True"]
    assert _finalize_with(monkeypatch, verdict="unchecked") == [
        "moderated:unchecked", "mark:unchecked", "take_down:notify=False"]


def test_too_long_is_refused_before_anything_else(monkeypatch):
    assert _finalize_with(monkeypatch, duration=61000) == ["mark:too_long", "take_down:notify=False"]


def test_dm_videos_skip_moderation(monkeypatch):
    assert _finalize_with(monkeypatch, prefix="dm/u7/abc") == ["poster", "video_url_set", "mark:ready"]
