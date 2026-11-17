"""Runs the real API against the local benchmark Postgres/Redis, with nothing external.

Started from this folder on purpose: the app reads `.env` from the working directory, and
MusicRantAPI/.env holds production values. Here there is no `.env`, so every setting is
either set below or blank.
"""
import os
import sys

API = "/Users/mariusss/Coding/MusicRant/MusicRantAPI"
LOCAL = "postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench"

assert not os.path.exists(".env"), "run from a folder without a .env"
os.environ.update({
    "DATABASE_URL": LOCAL,
    "MIRROR_DATABASE_URL": LOCAL,
    "REDIS_URL": "redis://localhost:6399/0",
    "SECRET_KEY": "local-loadtest-only-" + "x" * 40,
    "RATE_LIMIT_ENABLED": "false",
    "EMAIL_PROVIDER": "console",
    "LOG_LEVEL": "WARNING",
    # No AWS: no credentials, no metadata lookups, no shared config.
    "AWS_EC2_METADATA_DISABLED": "true",
    "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
    "AWS_CONFIG_FILE": "/dev/null",
})
for k in list(os.environ):
    if k.startswith(("AWS_ACCESS", "AWS_SECRET", "AWS_SESSION", "AWS_PROFILE")):
        del os.environ[k]
sys.path.insert(0, API)

from app.core.config import settings  # noqa: E402

assert "localhost:5544" in settings.DATABASE_URL and "localhost:6399" in settings.REDIS_URL
assert not settings.SQS_NORMAL_URL and not settings.MEILISEARCH_URL and not settings.FCM_PROJECT_ID

from app.workers.celery_app import celery_app  # noqa: E402

# Jobs go to an in-process queue nobody reads, instead of SQS.
celery_app.conf.update(broker_url="memory://", broker_transport_options={})

import main  # noqa: E402

app = main.app

if __name__ == "__main__":
    import uvicorn
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", timeout_keep_alive=75)
