"""EventBridge Scheduler's target when CRONS_VIA_EVENTBRIDGE is on: enqueues a Beat job.

It replaces the Beat container as the clock, not the workers: each schedule passes
{"job": "<BEAT_JOBS key>"} and this sends that same Celery task to the same queue, with the
same options (e.g. the drain's `expires`), exactly as Beat would. So the long and heavy jobs
still run on the workers, and this function needs no database, no Valkey and no VPC.
The schedules in infra/sam/template.yaml are generated from BEAT_JOBS
(scripts/gen_sam_schedules.py), and a test fails if the two ever differ.
"""
from __future__ import annotations

import logging

import app_secret

app_secret.load()  # celery_app reads the queue URLs from the settings

from app.workers.celery_app import BEAT_JOBS, celery_app  # noqa: E402

logger = logging.getLogger()
logger.setLevel(logging.INFO)


def handler(event, context):
    name = (event or {}).get("job")
    entry = BEAT_JOBS.get(name)
    if entry is None:
        raise ValueError(f"unknown cron job {name!r}; expected one of {sorted(BEAT_JOBS)}")
    options = dict(entry.get("options") or {})
    result = celery_app.send_task(entry["task"], **options)
    logger.info("enqueued %s (%s) as %s", name, entry["task"], result.id)
    return {"ok": True, "job": name, "task_id": result.id}
