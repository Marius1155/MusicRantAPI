# Shared image for the enrichment + cron Lambdas. Container image (not zip) because
# asyncpg/Pillow/firebase-admin/cryptography blow past the 250MB unzipped layer limit.
# Each SAM function selects its entrypoint via ImageConfig.Command.
FROM public.ecr.aws/lambda/python:3.12

# App deps (Celery stays: the cron Lambda enqueues every Beat job through it).
COPY requirements.txt ${LAMBDA_TASK_ROOT}/
RUN pip install --no-cache-dir -r ${LAMBDA_TASK_ROOT}/requirements.txt

COPY app ${LAMBDA_TASK_ROOT}/app
COPY infra/lambda/enrichment_handler.py ${LAMBDA_TASK_ROOT}/
COPY infra/lambda/cron_handler.py ${LAMBDA_TASK_ROOT}/
COPY infra/lambda/app_secret.py ${LAMBDA_TASK_ROOT}/

# Default; overridden per-function in template.yaml.
CMD ["enrichment_handler.handler"]
