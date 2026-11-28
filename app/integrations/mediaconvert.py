"""MediaConvert jobs for user-posted video.

We have no ffmpeg in the API image and the task is half a vCPU, so transcoding is submitted
rather than performed. One job produces both outputs we need: a capped MP4 for playback and a
handful of JPEG frames, which are what actually get moderated - Rekognition's video API is
$0.10/minute against $0.001 per image, so ten frames cost $0.01 where the whole clip would
cost $0.05 or more (MEDIA_S3_PLAN.md 5).
"""
from __future__ import annotations

import asyncio
import logging

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import settings

logger = logging.getLogger(__name__)

_client = None

# Frames are spread across the clip by capturing one every N seconds; 10 is the cap the job
# enforces, so a 60s clip gets one every 6s.
FRAME_CAPTURE_COUNT = 10

# Longest side of the transcode, whichever way up the clip is.
MAX_DIMENSION = 1280


class MediaConvertError(Exception):
    """Job submission or lookup failed."""


def configured() -> bool:
    return bool(settings.MEDIACONVERT_ROLE_ARN and settings.S3_MEDIA_BUCKET)


def _mediaconvert():
    """MediaConvert is account-specific: the regional endpoint has to be looked up once."""
    global _client
    if _client is None:
        endpoint = settings.MEDIACONVERT_ENDPOINT
        if not endpoint:
            probe = boto3.client("mediaconvert", region_name=settings.AWS_REGION)
            endpoint = probe.describe_endpoints()["Endpoints"][0]["Url"]
        _client = boto3.client(
            "mediaconvert", region_name=settings.AWS_REGION, endpoint_url=endpoint
        )
    return _client


def _timecode(seconds: int) -> str:
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}:00"


def _job_settings(input_url: str, output_prefix: str, duration_seconds: float) -> dict:
    interval = max(1, int(duration_seconds // FRAME_CAPTURE_COUNT) or 1)
    return {
        "Inputs": [{
            "FileInput": input_url,
            # Never transcode (and pay for) more than the limit plus a second. The extra second
            # is how the finalize step tells a clip that was too long from one that fits (D13).
            "InputClippings": [{"EndTimecode": _timecode(int(duration_seconds) + 1)}],
            "AudioSelectors": {"Audio Selector 1": {"DefaultSelection": "DEFAULT"}},
            # Phones record portrait as landscape frames plus a rotation matrix in the
            # container. MediaConvert ignores that by default, which turns every portrait clip
            # on its side; AUTO applies it.
            "VideoSelector": {"Rotate": "AUTO"},
            "TimecodeSource": "ZEROBASED",
        }],
        "OutputGroups": [
            {
                "Name": "mp4",
                "OutputGroupSettings": {
                    "Type": "FILE_GROUP_SETTINGS",
                    "FileGroupSettings": {"Destination": f"s3://{settings.S3_MEDIA_BUCKET}/{output_prefix}/"},
                },
                "Outputs": [{
                    "NameModifier": "720p",
                    "ContainerSettings": {"Container": "MP4", "Mp4Settings": {}},
                    "VideoDescription": {
                        # A square box with FIT_NO_UPSCALE caps the longest side and lets the
                        # frame follow the source aspect, so portrait comes out 720x1280 and
                        # landscape 1280x720 - no pillarboxing either way. Measured, not
                        # assumed: DEFAULT pads to the stated resolution.
                        "Width": MAX_DIMENSION,
                        "Height": MAX_DIMENSION,
                        "ScalingBehavior": "FIT_NO_UPSCALE",
                        "CodecSettings": {
                            "Codec": "H_264",
                            "H264Settings": {
                                "RateControlMode": "QVBR",
                                "MaxBitrate": 3_000_000,
                                "QualityTuningLevel": "SINGLE_PASS",
                            },
                        },
                    },
                    "AudioDescriptions": [{
                        "CodecSettings": {
                            "Codec": "AAC",
                            "AacSettings": {"Bitrate": 96000, "CodingMode": "CODING_MODE_2_0",
                                            "SampleRate": 48000},
                        },
                    }],
                }],
            },
            {
                "Name": "frames",
                "OutputGroupSettings": {
                    "Type": "FILE_GROUP_SETTINGS",
                    "FileGroupSettings": {
                        "Destination": f"s3://{settings.S3_MEDIA_BUCKET}/{output_prefix}/frames/"
                    },
                },
                "Outputs": [{
                    "NameModifier": "frame",
                    "ContainerSettings": {"Container": "RAW"},
                    "VideoDescription": {
                        "Width": MAX_DIMENSION,
                        "Height": MAX_DIMENSION,
                        "ScalingBehavior": "FIT_NO_UPSCALE",
                        "CodecSettings": {
                            "Codec": "FRAME_CAPTURE",
                            "FrameCaptureSettings": {
                                "FramerateNumerator": 1,
                                "FramerateDenominator": interval,
                                "MaxCaptures": FRAME_CAPTURE_COUNT,
                                "Quality": 80,
                            },
                        },
                    },
                }],
            },
        ],
        "TimecodeConfig": {"Source": "ZEROBASED"},
    }


async def submit(input_key: str, output_prefix: str, duration_seconds: float = 60.0) -> str:
    """Queue a transcode. Returns the job id to poll."""
    if not configured():
        raise MediaConvertError("MediaConvert is not configured")
    input_url = f"s3://{settings.S3_UPLOADS_BUCKET}/{input_key}"
    try:
        response = await asyncio.to_thread(
            _mediaconvert().create_job,
            Role=settings.MEDIACONVERT_ROLE_ARN,
            Settings=_job_settings(input_url, output_prefix, duration_seconds),
            StatusUpdateInterval="SECONDS_60",
        )
    except (BotoCoreError, ClientError) as exc:
        raise MediaConvertError(f"could not submit job for {input_key}: {exc}") from exc
    return response["Job"]["Id"]


async def job_state(job_id: str) -> tuple[str, str | None, int | None]:
    """(status, error message, output duration in ms once COMPLETE). Status is
    SUBMITTED/PROGRESSING/COMPLETE/ERROR/CANCELED."""
    try:
        job = (await asyncio.to_thread(_mediaconvert().get_job, Id=job_id))["Job"]
    except (BotoCoreError, ClientError) as exc:
        raise MediaConvertError(f"could not read job {job_id}: {exc}") from exc
    durations = [
        d.get("DurationInMs") for g in job.get("OutputGroupDetails") or []
        for d in g.get("OutputDetails") or [] if d.get("DurationInMs")
    ]
    return job["Status"], job.get("ErrorMessage"), max(durations) if durations else None
