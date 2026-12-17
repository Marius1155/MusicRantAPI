"""D14: ECS passes the whole app secret as MUSICRANT_APP_SECRET and config unpacks it. Run in
a subprocess so the environment of the test run itself is untouched."""
import json
import os
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]

PROBE = """
import json, os
from app.core.config import settings
print(json.dumps({
    "secret_env_left": "MUSICRANT_APP_SECRET" in os.environ,
    "SECRET_KEY": settings.SECRET_KEY,
    "YT_RESOLVE_SOFT_LIMIT": settings.YT_RESOLVE_SOFT_LIMIT,
    "CELERY_PERSISTENT_LOOP": settings.CELERY_PERSISTENT_LOOP,
    "APPLE_SIGNIN_PRIVATE_KEY": settings.APPLE_SIGNIN_PRIVATE_KEY,
    "AWS_ACCESS_KEY_ID": settings.AWS_ACCESS_KEY_ID,
    "REDIS_URL": settings.REDIS_URL,
    "env": {k: os.environ.get(k) for k in json.loads(os.environ["EXPECT_KEYS"])},
}))
"""


def _run(secret, extra_env=None, keys=()):
    env = {k: v for k, v in os.environ.items() if k not in ("SECRET_KEY", "REDIS_URL", "AWS_ACCESS_KEY_ID")}
    env.pop("DATABASE_URL", None)
    env.pop("MIRROR_DATABASE_URL", None)
    in_secret = json.loads(secret) if secret.startswith("{") and secret.endswith("}") else {}
    for name in ("DATABASE_URL", "MIRROR_DATABASE_URL"):
        if name not in in_secret:
            env[name] = "postgresql+asyncpg://u:p@localhost:1/x"
    env.update({
        "MUSICRANT_APP_SECRET": secret,
        "EXPECT_KEYS": json.dumps(list(keys)),
        **(extra_env or {}),
    })
    # cwd outside the repo so a local .env can't supply values
    return subprocess.run([sys.executable, "-c", PROBE], cwd="/", env={**env, "PYTHONPATH": str(ROOT)},
                          capture_output=True, text=True)


def test_every_key_arrives_as_its_own_setting():
    pem = "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n"
    secret = {"SECRET_KEY": "s" * 40, "YT_RESOLVE_SOFT_LIMIT": "5", "CELERY_PERSISTENT_LOOP": "true",
              "APPLE_SIGNIN_PRIVATE_KEY": pem, "AWS_ACCESS_KEY_ID": "AKIA-should-not-load",
              "SOME_LIST": "a,b", "A_NUMBER": 7}
    out = _run(json.dumps(secret), keys=["SOME_LIST", "A_NUMBER"])
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["secret_env_left"] is False  # the blob doesn't linger in the environment
    assert got["SECRET_KEY"] == "s" * 40 and got["YT_RESOLVE_SOFT_LIMIT"] == 5
    assert got["CELERY_PERSISTENT_LOOP"] is True and got["APPLE_SIGNIN_PRIVATE_KEY"] == pem
    assert got["AWS_ACCESS_KEY_ID"] == ""  # credentials come from the task role
    assert got["env"] == {"SOME_LIST": "a,b", "A_NUMBER": "7"}


def test_a_variable_set_directly_wins():
    out = _run(json.dumps({"REDIS_URL": "redis://from-secret", "SECRET_KEY": "s" * 40}),
               {"REDIS_URL": "redis://override"})
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["REDIS_URL"] == "redis://override"


def test_bad_json_stops_the_start():
    out = _run("{not json")
    assert out.returncode != 0 and "MUSICRANT_APP_SECRET is not valid JSON" in out.stderr


def test_every_production_key_name_unpacks():
    """The key names the old taskdefs listed one by one (from git) all arrive unchanged."""
    from app.core.config import Settings

    shown = subprocess.run(["git", "show", "HEAD:infra/ecs/taskdef-api.json"], cwd=ROOT,
                           capture_output=True, text=True).stdout
    if not shown:
        pytest.skip("no committed taskdef to read key names from")
    names = [s["name"] for s in json.loads(shown)["containerDefinitions"][0]["secrets"]
             if s["name"] not in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "MUSICRANT_APP_SECRET")]
    if not names:
        pytest.skip("the taskdef passes only the bundled secret; no per-key names left to check")

    def dummy(name):
        field = Settings.model_fields.get(name)
        kind = field.annotation if field else str
        if name.endswith("DATABASE_URL"):
            return "postgresql+asyncpg://u:p@h:5432/d"
        if name == "SECRET_KEY":
            return "k" * 40
        return {bool: "true", int: "1", float: "1.5"}.get(kind, f"value-of-{name}")

    secret = {n: dummy(n) for n in names}
    out = _run(json.dumps(secret), keys=names)
    assert out.returncode == 0, out.stderr[-2000:]
    assert json.loads(out.stdout)["env"] == secret
