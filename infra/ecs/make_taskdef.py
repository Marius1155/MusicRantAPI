"""Build the ECS task definitions (api, worker, beat) for the app.

Reads the key names from the Secrets Manager secret itself and points each at the matching
key. Only key references go into the output (no secret values), so the taskdef-*.json files
are safe to keep in git.

The key list used to come from the local .env, which silently broke every secret added
straight from the AWS console: it never appeared in .env, so it never made it into a
taskdef, so ECS never injected it and the app booted with the value unset and nothing in any
log to say so. That is how YOUTUBE_API_KEY and both HCAPTCHA_* keys went missing while being
perfectly correct in Secrets Manager. The secret is the authority, so read it from there.

Needs AWS credentials (it calls GetSecretValue), which the taskdefs cannot be correctly
generated without anyway.
"""
import json
import os
import pathlib
import subprocess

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

# Credentials come from the task IAM role, never as static env keys.
SKIP = {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}

SECRET_ID = "musicrant/app"


def secret_keys() -> list[str]:
    """Key names only - the values are fetched but never stored or printed."""
    raw = subprocess.run(
        ["aws", "secretsmanager", "get-secret-value",
         "--secret-id", SECRET_ID, "--query", "SecretString", "--output", "text"],
        capture_output=True, text=True, check=True,
    ).stdout
    return sorted(k for k in json.loads(raw) if k not in SKIP)


keys = secret_keys()

secrets = [{"name": k, "valueFrom": f"{SECRET_ARN}:{k}::"} for k in keys]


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
print(f"wrote api/worker/beat task defs with {len(secrets)} secret keys each")
