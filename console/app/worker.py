"""Celery: the worker runs the jobs (app/jobs.py), beat starts the scheduled checks.

    celery -A app.worker:celery worker     (compose service "worker")
    celery -A app.worker:celery beat       (compose service "beat")
    celery -A app.worker:celery worker -Q shell --pool threads
                                           (compose service "shell": live shells,
                                            app/shell.py; VEP_CONSOLE_SHELL_WORKER=1)

The web only enqueues (helpers.task_runner.enqueue). A task's live log reaches the
browser through Socket.IO's Redis message queue; cancel requests come back through
Redis (task_runner.RedisSignals). From nc-inflator.

Delivery: a job is acknowledged when the worker takes it (no acks_late). A job that
dies with its worker is not run a second time behind anyone's back: an update or a
reboot is not idempotent. It is marked as interrupted when the worker starts again.
"""
from __future__ import annotations

import logging
import os

from celery import Celery
from celery.signals import (
    after_setup_logger,
    after_setup_task_logger,
    worker_process_init,
    worker_ready,
)

from . import app, db
from .helpers import task_runner
from .helpers.redaction import install_redaction

logger = logging.getLogger(__name__)

# A scheduled check is interrupted after 10 minutes and killed two later, so a device
# that hangs can't hold a worker process for good.
PERIODIC = {"soft_time_limit": 10 * 60, "time_limit": 12 * 60}
STATUS_MINUTES = 15


def _every(seconds):
    """Beat options: a check still queued when the next one is due is dropped."""
    return {"expires": seconds}


celery = Celery("vep_console", broker=app.config.get("REDIS_URL"),
                backend=app.config.get("REDIS_URL"))
celery.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    # One job per worker process at a time; jobs run for minutes.
    worker_prefetch_multiplier=1,
    task_acks_late=False,
    task_ignore_result=True,
    # Longer than the longest job, so Redis never hands a running job to another worker.
    broker_transport_options={"visibility_timeout": 3 * 3600},
    broker_connection_retry_on_startup=True,
    # Live shells have their own worker, so they never take a job's place.
    task_routes={"vep_console.shell": {"queue": "shell"},
                 "vep_console.device_wan": {"queue": "shell"},
                 "vep_console.device_log": {"queue": "shell"}},
    beat_schedule={
        "sync-inventory": {"task": "vep_console.sync_inventory", "schedule": 30.0,
                           "options": _every(30)},
        "check-reachable": {"task": "vep_console.check_reachable", "schedule": 60.0,
                            "options": _every(60)},
        "collect-status": {"task": "vep_console.collect_status",
                           "schedule": STATUS_MINUTES * 60.0,
                           "options": _every(STATUS_MINUTES * 60)},
        "advance-rollouts": {"task": "vep_console.advance_rollouts", "schedule": 5.0,
                             "options": _every(5)},
        "reap-stale-tasks": {"task": "vep_console.reap_stale_tasks", "schedule": 60.0,
                             "options": _every(60)},
    },
)


@celery.task(name="vep_console.run_job")
def run_job(task_id, job_name, params):
    task_runner.execute_job(app, db, task_id, job_name, params)


@celery.task(name="vep_console.sync_inventory", **PERIODIC)
def sync_inventory():
    from . import fleet

    fleet.sync_inventory(app, db)


@celery.task(name="vep_console.check_reachable", **PERIODIC)
def check_reachable():
    from . import fleet, jobs

    fleet.check_reachable(app, db)
    jobs.collect_all(app, only_unread=True)


@celery.task(name="vep_console.collect_status", **PERIODIC)
def collect_status():
    from . import jobs

    jobs.collect_all(app)


@celery.task(name="vep_console.advance_rollouts", **PERIODIC)
def advance_rollouts():
    from . import rollouts

    rollouts.advance_all(app)


@celery.task(name="vep_console.reap_stale_tasks", **PERIODIC)
def reap_stale_tasks():
    task_runner.reap_stale_tasks(app, db)


@celery.task(name="vep_console.shell")
def shell(session_id, sid, device_id, cols, rows, username):
    from . import shell as shell_sessions

    shell_sessions.run_session(app, db, session_id, sid, device_id, cols, rows, username)


@celery.task(name="vep_console.device_wan")
def device_wan(sid, device_id):
    from . import live

    live.read_wan(app, db, sid, device_id)


@celery.task(name="vep_console.device_log")
def device_log(sid, device_id, service):
    from . import live

    live.read_log(app, db, sid, device_id, service)


@worker_process_init.connect
def _per_process(**_):
    """Each forked worker process: its own database connections (never the parent's
    sockets), and Socket.IO as an emitter through the message queue."""
    from flask_socketio import SocketIO

    with app.app_context():
        db.engine.dispose()
    task_runner.configure_signals(app.config.get("REDIS_URL"))
    task_runner.init_socketio(SocketIO(message_queue=app.config.get("REDIS_URL")))


@worker_ready.connect
def _mark_interrupted(**_):
    """There is one worker: a job still RUNNING when it starts died with the previous
    one (a crash, or a stop that outlasted the grace period). Not for the shell
    worker: it runs no jobs, and its restart says nothing about them."""
    if os.environ.get("VEP_CONSOLE_SHELL_WORKER") == "1":
        return
    task_runner.mark_interrupted(app, db)


@after_setup_logger.connect
@after_setup_task_logger.connect
def _redact_logs(**_):
    install_redaction()
