"""Build the ECS task definitions (api, worker, beat) for the app.

Reads env var names from .env and points each at the matching key in the Secrets
Manager secret. Only key references go into the output (no secret values), so the
taskdef-*.json files are safe to keep in git.
"""
import json
import pathlib

ACCOUNT = "314415809566"
REGION = "eu-central-1"
SECRET_ARN = "arn:aws:secretsmanager:eu-central-1:314415809566:secret:musicrant/app-mVl2AU"
IMAGE = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/musicrant:latest"
EXEC_ROLE = f"arn:aws:iam::{ACCOUNT}:role/musicrant-ecs-execution"
TASK_ROLE = f"arn:aws:iam::{ACCOUNT}:role/musicrant-ecs-task"

# Credentials come from the task IAM role, never as static env keys.
SKIP = {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}

keys = []
for line in pathlib.Path(".env").read_text().splitlines():
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k = line.split("=", 1)[0].strip()
        if k not in SKIP:
            keys.append(k)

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
