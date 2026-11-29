"""The Lambda path (infra/README.md), ready but off: schedules generated from Beat, the cron
Lambda enqueues exactly what Beat would, the Lambdas load the app secret, both switches."""
import importlib
import json
import os
import pathlib
import subprocess
import sys

import pytest
from celery.schedules import crontab

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra" / "lambda"))


def test_template_schedules_match_beat():
    from scripts import gen_sam_schedules as gen
    assert gen.current() == gen.block(), "run: python -m scripts.gen_sam_schedules"


def test_every_beat_job_has_a_schedule():
    from app.workers.celery_app import BEAT_JOBS
    from scripts import gen_sam_schedules as gen
    text = gen.current()
    for name in BEAT_JOBS:
        assert f'{{"job": "{name}"}}' in text


def test_crontab_conversion():
    from scripts.gen_sam_schedules import expression
    assert expression(crontab(minute="*/15")) == "rate(15 minutes)"
    assert expression(crontab(hour=3, minute=30)) == "cron(30 3 * * ? *)"
    with pytest.raises(ValueError):
        expression(crontab(hour=3, minute=0, day_of_week="mon"))


def test_cron_lambda_enqueues_the_beat_job_with_its_options(monkeypatch):
    cron = importlib.import_module("cron_handler")
    sent = []

    class Result:
        id = "t1"

    monkeypatch.setattr(cron.celery_app, "send_task", lambda name, **opts: sent.append((name, opts)) or Result())
    out = cron.handler({"job": "drain-sync-ledger"}, None)
    assert out["ok"] and sent == [("app.workers.import_tasks.drain_sync_ledger", {"queue": "import", "expires": 280})]
    cron.handler({"job": "purge-deleted-accounts"}, None)
    assert sent[-1] == ("app.workers.account_tasks.purge_deleted_accounts", {})
    with pytest.raises(ValueError):
        cron.handler({"job": "nope"}, None)


def test_lambdas_load_the_app_secret(monkeypatch):
    app_secret = importlib.import_module("app_secret")
    monkeypatch.delenv("MUSICRANT_APP_SECRET", raising=False)
    monkeypatch.setenv("APP_SECRET_ARN", "arn:aws:secretsmanager:x:1:secret:musicrant/app")

    class Client:
        def get_secret_value(self, SecretId):
            assert SecretId.endswith("musicrant/app")
            return {"SecretString": '{"SECRET_KEY": "s"}'}

    monkeypatch.setattr(app_secret.boto3, "client", lambda service: Client())
    app_secret.load()
    assert os.environ["MUSICRANT_APP_SECRET"] == '{"SECRET_KEY": "s"}'


def test_enrichment_switch(monkeypatch):
    from app.core.config import settings
    from app.workers import apple_tasks
    calls = []
    monkeypatch.setattr(apple_tasks, "send_enrichment", lambda task, oid: calls.append(("sqs", task, oid)))
    monkeypatch.setattr(apple_tasks.enrich_song, "delay", lambda oid: calls.append(("celery", oid)))
    apple_tasks.enqueue_song_enrichment(5, force=True)
    monkeypatch.setattr(settings, "ENRICHMENT_VIA_LAMBDA", True)
    apple_tasks.enqueue_song_enrichment(6, force=True)
    assert calls == [("celery", 5), ("sqs", "enrich_song", 6)]


def test_crons_switch_empties_beat_but_keeps_the_jobs():
    probe = ("import json; from app.workers.celery_app import BEAT_JOBS, celery_app; "
             "print(json.dumps([len(BEAT_JOBS), len(celery_app.conf.beat_schedule)]))")
    env = {**os.environ, "CRONS_VIA_EVENTBRIDGE": "true"}
    out = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[-1500:]
    jobs, scheduled = json.loads(out.stdout.strip().splitlines()[-1])
    assert jobs == 12 and scheduled == 0
