# Loaded by gunicorn from the working directory (/code). Command-line flags and
# GUNICORN_CMD_ARGS override these values.
import logging
import os
import typing

from banjo_utils.health import is_health_probe_path

bind = os.environ.get("GUNICORN_BIND", "0.0.0.0:8000")
workers = int(os.environ.get("GUNICORN_WORKERS", "2"))
worker_class = "uvicorn_worker.UvicornWorker"
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "60"))
accesslog = "-"
errorlog = "-"


class _IgnoreHealthyProbes(logging.Filter):
    """Drop 2xx access-log lines for /healthz/* probes; keep probe errors.

    uvicorn.access record args: (client, method, path?query, http_version, status).
    """

    @typing.override
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args if isinstance(record.args, tuple) else ()
        if len(args) != 5:
            return True
        path = str(args[2]).split("?", 1)[0]
        status = str(args[4])
        return not (is_health_probe_path(path) and status.startswith("2"))


def on_starting(server: object) -> None:
    logging.getLogger("uvicorn.access").addFilter(_IgnoreHealthyProbes())
