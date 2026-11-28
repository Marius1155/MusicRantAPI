import asyncio

import pytest
from fastapi import HTTPException

from app.models.videos import VideoJob, VideoJobStatus
from app.services import video_jobs


class _Db:
    def __init__(self, job):
        self.job = job

    async def scalar(self, _stmt):
        return self.job


def _job(**kw):
    base = dict(id=1, user_id=7, purpose="dm", conversation_id=3, prefix="dm/3/t",
                status=VideoJobStatus.READY, url="https://cdn/x.mp4", consumed=False)
    base.update(kw)
    return VideoJob(**base)


def test_ready_job_is_taken_once():
    job = _job()
    assert asyncio.run(video_jobs.take_ready(_Db(job), 1, 7, "dm", 3)) is job
    assert job.consumed
    with pytest.raises(HTTPException) as e:
        asyncio.run(video_jobs.take_ready(_Db(job), 1, 7, "dm", 3))
    assert e.value.status_code == 409


@pytest.mark.parametrize("kw,user,purpose,conv,code", [
    ({}, 8, "dm", 3, 404),                                   # someone else's
    ({}, 7, "post", None, 404),                              # wrong purpose
    ({}, 7, "dm", 4, 404),                                   # another conversation
    ({"status": VideoJobStatus.PROCESSING}, 7, "dm", 3, 409),
    ({"status": VideoJobStatus.REJECTED}, 7, "dm", 3, 422),
    ({"status": VideoJobStatus.FAILED}, 7, "dm", 3, 422),
])
def test_refusals(kw, user, purpose, conv, code):
    with pytest.raises(HTTPException) as e:
        asyncio.run(video_jobs.take_ready(_Db(_job(**kw)), 1, user, purpose, conv))
    assert e.value.status_code == code


def test_frame_verdicts_fail_closed(monkeypatch):
    from app.integrations import s3_media
    from app.workers import video_tasks

    monkeypatch.setattr(video_tasks.settings, "MEDIA_MODERATION", "rekognition")
    monkeypatch.setattr(video_tasks, "_MODERATION_RETRY_DELAYS", (0, 0))
    verdicts = {b"ok": "approved", b"bad": "rejected"}
    flaky = {"left": 1}

    async def moderate(data):
        if data == b"err":
            raise s3_media.MediaError("down")
        if data == b"flaky":
            if flaky["left"]:
                flaky["left"] -= 1
                raise s3_media.MediaError("blip")
            return "approved"
        return verdicts[data]

    monkeypatch.setattr(s3_media, "moderate", moderate)
    frames = [(f"f{i}", b"ok") for i in range(9)]
    assert asyncio.run(video_tasks._frames_verdict(frames)) == "ok"
    assert asyncio.run(video_tasks._frames_verdict(frames + [("f9", b"bad")])) == "rejected"
    # A frame that never gets an answer refuses the clip instead of passing it (D13).
    assert asyncio.run(video_tasks._frames_verdict(frames + [("f9", b"err")])) == "unchecked"
    # One that answers on a retry is fine.
    assert asyncio.run(video_tasks._frames_verdict(frames + [("f9", b"flaky")])) == "ok"
    # No frames at all is not a pass.
    assert asyncio.run(video_tasks._frames_verdict([])) == "unchecked"


def test_polling_backs_off():
    from app.workers import video_tasks

    assert video_tasks._next_poll(0) == 3
    assert video_tasks._next_poll(video_tasks._FAST_POLLS) == 20
