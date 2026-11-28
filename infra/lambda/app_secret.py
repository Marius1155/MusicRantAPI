"""Puts the `musicrant/app` secret into MUSICRANT_APP_SECRET before app.core.config loads.

The same single variable ECS injects (audit D14), so the Lambdas get exactly the settings the
tasks get, with no list of keys to keep in sync. Lambda can't inject a secret into the
environment itself, so it is fetched once per cold start. A variable set on the function
(DATABASE_URL pointing at RDS Proxy) still wins over the secret's copy.
"""
from __future__ import annotations

import os

import boto3


def load() -> None:
    if os.environ.get("MUSICRANT_APP_SECRET"):
        return
    arn = os.environ.get("APP_SECRET_ARN")
    if not arn:
        return
    value = boto3.client("secretsmanager").get_secret_value(SecretId=arn)["SecretString"]
    os.environ["MUSICRANT_APP_SECRET"] = value
