import atexit
import logging
import os
import signal
import subprocess
import sys
import typing
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandParser
from django.utils import autoreload

logger = logging.getLogger(__name__)

WORKER_COMMAND = (sys.executable, "-m", "celery", "-A", "main", "worker", "-l", "INFO")
# Project code the reloader watches, besides the modules this process imports.
WATCHED_DIRS = ("apps", "main")
# Time a stopping worker gets to finish its tasks before it is killed: one batch of the `jobs`
# queue. docker-compose.yml gives `worker-jobs` the same stop_grace_period.
STOP_TIMEOUT_SECONDS = 120
# Signals that stop the command: `docker compose stop` (SIGTERM) and Ctrl+C (SIGINT).
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)
# Exit code of a reloader child that saw a code change and wants a new child.
RELOAD_EXIT_CODE = 3


def watch_project_code(sender: autoreload.BaseReloader, **_: typing.Any) -> None:
    """Watch every Python file under WATCHED_DIRS, also modules only the worker imports (tasks.py)."""
    for name in WATCHED_DIRS:
        sender.watch_dir(settings.BASE_DIR / name, "**/*.py")


def stop_worker(process: subprocess.Popen[bytes]) -> None:
    """Send SIGTERM (warm shutdown), then SIGKILL after STOP_TIMEOUT_SECONDS.

    Stop signals are ignored from here on: one arriving during the wait would end this process
    before the worker has stopped.
    """
    if process.poll() is not None:
        return
    for signum in STOP_SIGNALS:
        signal.signal(signum, signal.SIG_IGN)
    process.terminate()
    try:
        process.wait(timeout=STOP_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def run_worker(celery_args: list[str]) -> None:
    """Start the worker as a child process and stop it when this process exits.

    The reloader exits this process on a code change (exit code 3, then the parent starts a new
    one) and on SIGTERM or SIGINT. The atexit hook stops the worker in each case, so no worker
    outlives the process that started it. The worker runs in its own process group, so Ctrl+C in a
    terminal does not reach it either: its only stop signal is the SIGTERM from stop_worker.
    """
    process = subprocess.Popen(  # noqa: S603 (fixed command plus the caller's arguments)
        [*WORKER_COMMAND, *celery_args],
        process_group=0,
    )
    atexit.register(stop_worker, process)
    returncode = process.wait()
    if returncode:
        logger.warning("Celery worker exited with code %s; it starts again on the next code change.", returncode)


class ReloaderParent:
    """Run the reloader child, start a new one after each code change, and stop it on SIGTERM or SIGINT.

    Replaces autoreload.restart_with_reloader(), which keeps no handle on the child. A stop signal
    goes to the child process only, never to a process group: in a container this process is
    PID 1, and a signal to process group 1 reaches every process in the container, the worker too.
    """

    def __init__(self) -> None:
        self.child: subprocess.Popen[bytes] | None = None
        self.stopping = False

    def stop(self, *_: typing.Any) -> None:
        for signum in STOP_SIGNALS:
            signal.signal(signum, signal.SIG_IGN)
        self.stopping = True
        if self.child is not None:
            self.child.terminate()

    def run(self) -> int:
        env = {**os.environ, autoreload.DJANGO_AUTORELOAD_ENV: "true"}
        args = autoreload.get_child_arguments()
        for signum in STOP_SIGNALS:
            signal.signal(signum, self.stop)
        while True:
            self.child = subprocess.Popen(args, env=env, close_fds=False)  # noqa: S603 (this command's own arguments)
            if self.stopping:  # a stop signal arrived while the child was starting
                self.child.terminate()
            returncode = self.child.wait()
            if returncode != RELOAD_EXIT_CODE or self.stopping:
                return returncode


class Command(BaseCommand):
    help = (
        "Local development only: run a Celery worker and restart it when a Python file changes. "
        "Pass worker arguments after `--`, e.g. `./manage.py run_celery_dev -- -Q default --concurrency 2`."
    )

    @typing.override
    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("celery_args", nargs="*", help="Extra `celery worker` arguments.")

    @typing.override
    def handle(self, *args: typing.Any, **options: typing.Any) -> None:
        # banjo-utils touches the heartbeat file but does not create its directory.
        heartbeat_file = os.environ.get("BANJO_CELERY_HEARTBEAT_FILE")
        if heartbeat_file:
            Path(heartbeat_file).parent.mkdir(parents=True, exist_ok=True)

        if os.environ.get(autoreload.DJANGO_AUTORELOAD_ENV) == "true":
            # Reloader child: runs the worker; SIGTERM exits it (sys.exit(0)) and atexit stops the worker.
            autoreload.autoreload_started.connect(watch_project_code)
            autoreload.run_with_reloader(run_worker, options["celery_args"])
            return

        # Parent: exits once the child has stopped the worker.
        sys.exit(ReloaderParent().run())
