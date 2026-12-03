#!/bin/bash
# docker-compose.yml only. Compose sets GUNICORN_CMD_ARGS=--reload --workers=1.
set -euo pipefail

./manage.py wait_for_resources --db --cache --celery-broker --s3

exec gunicorn main.asgi:application
