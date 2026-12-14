import os
import signal
import subprocess
import typing
from unittest import mock

import pytest
import yaml
from django.conf import settings
from django.core.management import call_command
from django.utils import autoreload

from apps.common.management.commands import run_celery_dev

if typing.TYPE_CHECKING:
    from pathlib import Path

CELERY_ARGS = ["-Q", "default", "--concurrency", "2"]


def test_parent_starts_a_new_child_after_each_reload() -> None:
    env = {k: v for k, v in os.environ.items() if k != autoreload.DJANGO_AUTORELOAD_ENV}
    reloaded, stopped = mock.Mock(spec=subprocess.Popen), mock.Mock(spec=subprocess.Popen)
    reloaded.wait.return_value = run_celery_dev.RELOAD_EXIT_CODE
    stopped.wait.return_value = 0
    with (
        mock.patch.dict(os.environ, env, clear=True),
        mock.patch.object(autoreload, "get_child_arguments", return_value=["manage.py", "run_celery_dev"]),
        mock.patch("subprocess.Popen", side_effect=[reloaded, stopped]) as popen,
        mock.patch("signal.signal") as set_handler,
        pytest.raises(SystemExit) as exit_info,
    ):
        call_command("run_celery_dev", "--", *CELERY_ARGS)
    assert exit_info.value.code == 0
    assert popen.call_count == 2
    assert popen.call_args.args == (["manage.py", "run_celery_dev"],)
    assert popen.call_args.kwargs["env"][autoreload.DJANGO_AUTORELOAD_ENV] == "true"
    assert [c.args[0] for c in set_handler.call_args_list] == [signal.SIGTERM, signal.SIGINT]


def test_parent_stop_terminates_only_the_child() -> None:
    parent = run_celery_dev.ReloaderParent()
    parent.child = mock.Mock(spec=subprocess.Popen)
    with mock.patch("signal.signal") as set_handler, mock.patch("os.killpg") as killpg:
        parent.stop(signal.SIGTERM, None)
    parent.child.terminate.assert_called_once_with()
    killpg.assert_not_called()
    # Later stop signals are ignored, so the child gets one SIGTERM.
    assert set_handler.call_args_list == [
        mock.call(signal.SIGTERM, signal.SIG_IGN),
        mock.call(signal.SIGINT, signal.SIG_IGN),
    ]


def test_parent_does_not_restart_a_stopped_child() -> None:
    parent = run_celery_dev.ReloaderParent()
    child = mock.Mock(spec=subprocess.Popen)

    def stop_while_running() -> int:
        parent.stopping = True
        return run_celery_dev.RELOAD_EXIT_CODE

    child.wait.side_effect = stop_while_running
    with (
        mock.patch.object(autoreload, "get_child_arguments", return_value=["manage.py"]),
        mock.patch("subprocess.Popen", return_value=child) as popen,
        mock.patch("signal.signal"),
    ):
        assert parent.run() == run_celery_dev.RELOAD_EXIT_CODE
    popen.assert_called_once()


def test_child_runs_the_worker_with_extra_arguments() -> None:
    with (
        mock.patch.dict(os.environ, {autoreload.DJANGO_AUTORELOAD_ENV: "true"}),
        mock.patch.object(autoreload, "run_with_reloader") as run_with_reloader,
    ):
        try:
            call_command("run_celery_dev", "--", *CELERY_ARGS)
        finally:
            autoreload.autoreload_started.disconnect(run_celery_dev.watch_project_code)
    run_with_reloader.assert_called_once_with(run_celery_dev.run_worker, CELERY_ARGS)


def test_creates_the_heartbeat_directory(tmp_path: Path) -> None:
    env = {autoreload.DJANGO_AUTORELOAD_ENV: "true", "BANJO_CELERY_HEARTBEAT_FILE": str(tmp_path / "celery" / "heartbeat")}
    with (
        mock.patch.dict(os.environ, env),
        mock.patch.object(autoreload, "run_with_reloader"),
    ):
        try:
            call_command("run_celery_dev")
        finally:
            autoreload.autoreload_started.disconnect(run_celery_dev.watch_project_code)
    assert (tmp_path / "celery").is_dir()


def test_run_worker_starts_celery_and_stops_it_at_exit() -> None:
    process = mock.Mock(spec=subprocess.Popen)
    process.wait.return_value = 0
    with (
        mock.patch("subprocess.Popen", return_value=process) as popen,
        mock.patch("atexit.register") as register,
    ):
        run_celery_dev.run_worker(CELERY_ARGS)
    # process_group=0: Ctrl+C in a terminal does not reach the worker, only stop_worker signals it.
    popen.assert_called_once_with([*run_celery_dev.WORKER_COMMAND, *CELERY_ARGS], process_group=0)
    assert popen.call_args.args[0][1:8] == ["-m", "celery", "-A", "main", "worker", "-l", "INFO"]
    register.assert_called_once_with(run_celery_dev.stop_worker, process)


def test_stop_worker_terminates_then_kills() -> None:
    process = mock.Mock(spec=subprocess.Popen)
    process.poll.return_value = None
    process.wait.side_effect = [subprocess.TimeoutExpired("celery", 10), 0]
    with mock.patch("signal.signal") as set_handler:
        run_celery_dev.stop_worker(process)
    process.terminate.assert_called_once_with()
    process.kill.assert_called_once_with()
    # A second stop signal must not end the process while it waits for the worker.
    assert set_handler.call_args_list == [
        mock.call(signal.SIGTERM, signal.SIG_IGN),
        mock.call(signal.SIGINT, signal.SIG_IGN),
    ]


def test_a_stopping_jobs_worker_gets_the_grace_period_of_a_batch() -> None:
    compose = yaml.safe_load((settings.BASE_DIR / "docker-compose.yml").read_text())
    # `docker compose stop worker-jobs` kills the container after its stop_grace_period.
    assert compose["services"]["worker-jobs"]["stop_grace_period"] == "120s"
    process = mock.Mock(spec=subprocess.Popen)
    process.poll.return_value = None
    with mock.patch("signal.signal"):
        run_celery_dev.stop_worker(process)
    process.wait.assert_called_once_with(timeout=120)


def test_stop_worker_skips_an_exited_worker() -> None:
    process = mock.Mock(spec=subprocess.Popen)
    process.poll.return_value = 0
    run_celery_dev.stop_worker(process)
    process.terminate.assert_not_called()


def test_watches_project_code() -> None:
    reloader = autoreload.StatReloader()
    run_celery_dev.watch_project_code(reloader)
    assert dict(reloader.directory_globs) == {
        settings.BASE_DIR / "apps": {"**/*.py"},
        settings.BASE_DIR / "main": {"**/*.py"},
    }
