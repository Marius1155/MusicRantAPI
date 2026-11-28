"""Build the ECS task definitions (api, worker, beat) for the app.

The whole `musicrant/app` secret is injected as one variable, MUSICRANT_APP_SECRET, which
`app/core/config.py` unpacks into the individual settings at start (audit D14). So the
deploy never reads the secret: it used to call GetSecretValue just to list the key names,
which meant the GitHub deploy role could read every production secret. And a key added in
the console still reaches the app with no code change, which is what the key list was for
(YOUTUBE_API_KEY and both HCAPTCHA_* keys once went missing because a list was stale).

Needs no AWS credentials. The output holds only the secret's ARN, so it's safe in git.
"""
import json
import os
import pathlib

ACCOUNT = "314415809566"
REGION = "eu-central-1"
SECRET_ARN = "arn:aws:secretsmanager:eu-central-1:314415809566:secret:musicrant/app-mVl2AU"
# The deploy passes the commit it just built, so each task definition revision names one
# exact image: a rollback is "point the service at the previous revision", and a task that
# restarts mid-deploy cannot pick up a newer image than its siblings. Local runs get latest.
IMAGE_TAG = os.environ.get("IMAGE_TAG", "latest")
IMAGE = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/musicrant:{IMAGE_TAG}"
EXEC_ROLE = f"arn:aws:iam::{ACCOUNT}:role/musicrant-ecs-execution"
TASK_ROLE = f"arn:aws:iam::{ACCOUNT}:role/musicrant-ecs-task"

SECRET_ENV = "MUSICRANT_APP_SECRET"  # must match APP_SECRET_ENV in app/core/config.py
secrets = [{"name": SECRET_ENV, "valueFrom": SECRET_ARN}]


def taskdef(family, container_name, cpu, mem, prefix, command=None, port=None):
    container = {
        "name": container_name,
        "image": IMAGE,
        "essential": True,
        "secrets": secrets,
        "logConfiguration": {
            "logDriver": "awslogs",
            "options": {
                "awslogs-group": "/ecs/musicrant",
                "awslogs-region": REGION,
                "awslogs-stream-prefix": prefix,
            },
        },
    }
    if command:
        container["command"] = command
    if port:
        container["portMappings"] = [{"containerPort": port, "protocol": "tcp"}]
    return {
        "family": family,
        "networkMode": "awsvpc",
        "requiresCompatibilities": ["FARGATE"],
        "cpu": cpu,
        "memory": mem,
        "runtimePlatform": {"cpuArchitecture": "X86_64", "operatingSystemFamily": "LINUX"},
        "executionRoleArn": EXEC_ROLE,
        "taskRoleArn": TASK_ROLE,
        "containerDefinitions": [container],
    }


WORKER_CMD = ["celery", "-A", "app.workers.celery_app", "worker",
              "-Q", "high_priority,normal,import,enrichment", "--concurrency", "2", "--loglevel", "info"]
BEAT_CMD = ["celery", "-A", "app.workers.celery_app", "beat", "--loglevel", "info"]

out = pathlib.Path("infra/ecs")
out.mkdir(parents=True, exist_ok=True)
(out / "taskdef-api.json").write_text(json.dumps(
    taskdef("musicrant-api", "api", "512", "1024", "api", port=8000), indent=2))
(out / "taskdef-worker.json").write_text(json.dumps(
    taskdef("musicrant-worker", "worker", "512", "1024", "worker", command=WORKER_CMD), indent=2))
(out / "taskdef-beat.json").write_text(json.dumps(
    taskdef("musicrant-beat", "beat", "256", "512", "beat", command=BEAT_CMD), indent=2))
print(f"wrote api/worker/beat task defs; the whole secret goes in as {SECRET_ENV}")
