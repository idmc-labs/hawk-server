#!/bin/bash
set -euo pipefail

./manage.py wait_for_resources --db --cache --s3

if [ "${CI:-false}" == "true" ]; then
    # Prints migration logs and creates the reusable test database.
    ./manage.py test --keepdb -v 2 main.tests.test_fake.FakeTest
    exec pytest --cov-report=xml --junitxml=junit.xml --durations=10 "$@"
fi

exec pytest "$@"
