#!/bin/bash
# docker-compose.yml only. Kubernetes runs `celery -A main worker` directly (helm/values.yaml).
set -euo pipefail

./manage.py wait_for_resources --db --cache --celery-broker --s3

# Restarts the worker when a Python file under apps/ or main/ changes.
# Extra arguments (-Q, --concurrency) go to `celery -A main worker -l INFO`.
exec ./manage.py run_celery_dev -- "$@"
