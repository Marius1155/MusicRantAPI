# One image for the API/WS app, the Celery workers, and beat. The ECS service overrides
# the command per role; the default here is the web app.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DEFAULT_TIMEOUT=60 \
    PIP_RETRIES=10

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# Run as a non-root user.
RUN useradd --create-home appuser && chown -R appuser /app
USER appuser

EXPOSE 8000

# Default role = API + WebSockets. Workers and beat override this in their task definitions:
#   celery -A app.workers.celery_app worker -Q high_priority,normal,import --concurrency 4
#   celery -A app.workers.celery_app beat
# The API applies pending migrations first (scripts/migrate_on_start.py) so code and schema
# ship together; if that fails the task exits and ECS keeps the previous one serving.
CMD ["sh", "-c", "python -m scripts.migrate_on_start && exec uvicorn main:app --host 0.0.0.0 --port 8000"]
