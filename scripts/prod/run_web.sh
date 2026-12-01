#!/bin/bash
# Image CMD and helm `api.command`.
set -euo pipefail

./manage.py wait_for_resources --db --cache --celery-broker --s3

exec gunicorn main.asgi:application
