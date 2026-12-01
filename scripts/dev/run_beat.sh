#!/bin/bash
# docker-compose.yml only. Kubernetes runs `celery -A main beat` directly (helm/values.yaml).
set -euo pipefail

./manage.py wait_for_resources --celery-broker

# Scheduler and schedule file come from CELERY_BEAT_SCHEDULER and CELERY_BEAT_SCHEDULE_FILENAME.
# Run exactly one beat process per deployment.
exec celery -A main beat -l INFO "$@"
