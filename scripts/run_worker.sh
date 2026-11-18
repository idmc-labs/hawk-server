#!/bin/bash
set -euo pipefail

./manage.py wait_for_resources --db --cache --celery-broker --s3

# Without -Q the worker consumes CELERY_TASK_DEFAULT_QUEUE ("default").
# Extra arguments (-Q, --concurrency) come from the caller, e.g. banjo-helm `celeryArgs`.
exec celery -A main worker -l INFO "$@"
