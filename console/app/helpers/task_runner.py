"""Runs tasks and gives them their TaskContext (log, confirm/prompt, cancel).

Where a task runs: in the Celery worker when Redis is configured (the stack,
see app/worker.py), else in a thread of this process (tests, a checkout without
the stack). Either way the task gets the same TaskContext. What crosses process
boundaries (cancel requests, questions and answers) goes through ``_signals``:
LocalSignals in-process, RedisSignals between the web and the worker.
"""
import contextlib
import json
import logging
import re
import threading
import uuid
from datetime import datetime, timedelta

from flask import has_app_context

from ..models.task import Task, TaskLog, TaskStatus
from .redaction import redact

try:  # raised in the worker when a job outlives its soft time limit (see time_limits)
    from celery.exceptions import SoftTimeLimitExceeded
except ImportError:  # pragma: no cover - celery is a dependency of the image
    class SoftTimeLimitExceeded(Exception):
        pass

logger = logging.getLogger(__name__)

_socketio = None


class TaskError(Exception):
    """Raised by ctx.error() to stop task execution. Already logged — do not re-log."""
    pass


class TaskCancelled(Exception):
    """Raised inside a task when a user requested cancellation. Carries the username."""
    pass

TASK_TIMEOUT = timedelta(minutes=15)

# Per-task-name overrides for jobs that legitimately run longer than the
# default. Used both by the running task (ctx.log checks) and the reaper.
TASK_TIMEOUTS = {
    "collect_status": timedelta(minutes=5),
    "refresh_host_key": timedelta(minutes=2),
    "upgrade_packages": timedelta(hours=1),
    "update_ncubed": timedelta(minutes=30),
    "reboot": timedelta(minutes=20),
}


# A task's timeout is checked when it logs a line; a command that hangs without output
# never logs. So the worker also gets hard limits per job (enqueue): SOFT_GRACE after
# the timeout the job is interrupted (SoftTimeLimitExceeded, logged, on_fail runs),
# KILL_AFTER later still its process is killed and replaced, which frees the slot.
# The reaper marks a RUNNING task dead REAP_AFTER that, and kills it for good measure.
SOFT_GRACE = timedelta(minutes=2)
KILL_AFTER = timedelta(minutes=3)
REAP_AFTER = timedelta(minutes=1)
UNFINISHED = (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.WAITING_FOR_INPUT)


def time_limits(task_name):
    """(soft, hard) seconds for the Celery message of this job."""
    soft = get_task_timeout(task_name) + SOFT_GRACE
    return int(soft.total_seconds()), int((soft + KILL_AFTER).total_seconds())


def get_task_timeout(task_name):
    return TASK_TIMEOUTS.get(task_name, TASK_TIMEOUT)

# LocalSignals' state: routes input responses to the right TaskContext.
_pending_input_requests = {}  # request_id -> TaskContext
_task_pending_requests = {}   # task_id -> {request_id, type, question}

# Cancellation is cooperative: a request is recorded and the task acts on it at
# its next log or input point (a running command can't be interrupted).
_cancel_requests = {}  # task_id -> username that requested the cancel


class LocalSignals:
    """Cancel requests, questions and answers between threads of one process."""

    def request_cancel(self, task_id, requested_by):
        _cancel_requests[task_id] = requested_by
        pending = _task_pending_requests.get(task_id)
        if pending:
            ctx = _pending_input_requests.get(pending["request_id"])
            if ctx:
                ctx.receive_input(pending["request_id"], None)

    def cancelled_by(self, task_id):
        return _cancel_requests.get(task_id)

    def open_request(self, ctx, request):
        ctx._pending_inputs[request["request_id"]] = {"event": threading.Event(), "value": None}
        _pending_input_requests[request["request_id"]] = ctx
        _task_pending_requests[ctx.task_id] = request

    def pending(self, task_id):
        return _task_pending_requests.get(task_id)

    def pending_for_request(self, request_id):
        ctx = _pending_input_requests.get(request_id)
        return _task_pending_requests.get(ctx.task_id) if ctx else None

    def task_of(self, request_id):
        ctx = _pending_input_requests.get(request_id)
        return ctx.task_id if ctx else None

    def answer(self, request_id, value):
        ctx = _pending_input_requests.get(request_id)
        if not ctx:
            return None
        ctx.receive_input(request_id, value)
        return ctx.task_id

    def wait(self, ctx, request_id, timeout):
        """(answered, value); False when the timeout passed."""
        entry = ctx._pending_inputs[request_id]
        return entry["event"].wait(timeout=timeout), entry["value"]

    def close_request(self, ctx, request_id):
        _pending_input_requests.pop(request_id, None)
        _task_pending_requests.pop(ctx.task_id, None)
        ctx._pending_inputs.pop(request_id, None)

    def clear(self, task_id):
        _task_pending_requests.pop(task_id, None)
        _cancel_requests.pop(task_id, None)


class RedisSignals:
    """The same between the web (which receives clicks and answers) and the worker
    (which runs the task). Keys expire after a day, so nothing piles up when a
    worker dies mid-task."""

    TTL = 24 * 3600

    def __init__(self, client):
        self.redis = client

    @staticmethod
    def _key(*parts):
        return "vep-console:" + ":".join(str(p) for p in parts)

    def request_cancel(self, task_id, requested_by):
        self.redis.set(self._key("task", task_id, "cancel"), requested_by, ex=self.TTL)
        pending = self.pending(task_id)
        if pending:  # wake the task waiting for an answer
            self._push(pending["request_id"], {"cancel": True})

    def cancelled_by(self, task_id):
        value = self.redis.get(self._key("task", task_id, "cancel"))
        return value.decode() if isinstance(value, bytes) else value

    def open_request(self, ctx, request):
        self.redis.set(self._key("task", ctx.task_id, "pending"), json.dumps(request), ex=self.TTL)
        self.redis.set(self._key("request", request["request_id"]), ctx.task_id, ex=self.TTL)

    def pending(self, task_id):
        value = self.redis.get(self._key("task", task_id, "pending"))
        return json.loads(value) if value else None

    def pending_for_request(self, request_id):
        task_id = self.task_of(request_id)
        return self.pending(task_id) if task_id is not None else None

    def task_of(self, request_id):
        task_id = self.redis.get(self._key("request", request_id))
        return int(task_id) if task_id is not None else None

    def answer(self, request_id, value):
        """Hand an answer to the waiting task; its id, or None for an unknown or
        closed request."""
        task_id = self.redis.get(self._key("request", request_id))
        if task_id is None:
            return None
        self._push(request_id, {"value": value})
        return int(task_id)

    def _push(self, request_id, item):
        key = self._key("answer", request_id)
        self.redis.rpush(key, json.dumps(item))
        self.redis.expire(key, self.TTL)

    def wait(self, ctx, request_id, timeout):
        item = self.redis.blpop([self._key("answer", request_id)], timeout=max(1, int(timeout)))
        if item is None:
            return False, None
        return True, json.loads(item[1]).get("value")

    def close_request(self, ctx, request_id):
        self.redis.delete(
            self._key("task", ctx.task_id, "pending"),
            self._key("request", request_id),
            self._key("answer", request_id),
        )

    def clear(self, task_id):
        self.redis.delete(self._key("task", task_id, "cancel"),
                          self._key("task", task_id, "pending"))


_signals = LocalSignals()


def configure_signals(redis_url=None):
    """RedisSignals when Redis is configured (web, worker, beat), else LocalSignals."""
    global _signals
    if redis_url:
        import redis

        _signals = RedisSignals(redis.Redis.from_url(redis_url))
    else:
        _signals = LocalSignals()
    return _signals


def request_task_cancel(task_id, requested_by="user"):
    """Flag a task for cancellation and wake it if it is blocked on user input."""
    _signals.request_cancel(task_id, requested_by)


def pending_input_request(task_id):
    """The question a task is waiting on, for clients that join late; or None."""
    return _signals.pending(task_id)


def task_of(request_id):
    """The id of the task waiting on this request, or None."""
    return _signals.task_of(request_id)


def pending_for_request(request_id):
    """The open question with this request id, or None."""
    return _signals.pending_for_request(request_id)


def answer_input_request(request_id, value):
    """Deliver an operator's answer; the task's id, or None when no task waits on
    that request."""
    return _signals.answer(request_id, value)


def init_socketio(socketio):
    global _socketio
    _socketio = socketio


def user_room(user_id):
    """Socket.IO room only that user's own browser tabs are in."""
    return f"user_{user_id}"


class TaskContext:
    def __init__(self, app, db, task_id, timeout=TASK_TIMEOUT):
        self._app = app
        self._db = db
        self._task_id = task_id
        self._timeout = timeout
        self._sequence = 0
        self._room = f"task_{task_id}"
        self._start_time = datetime.utcnow()
        self._pending_inputs = {}  # request_id -> {event, value}
        # Values masked in every log line and prompt (see helpers.redaction)
        self._secrets = set()
        # Who started the task: the only one a generated secret is shown to
        self._owner_name = None
        self._owner_id = None

    def add_secret(self, *values):
        """Mask these values wherever they would appear in this task's log."""
        self._secrets.update(v for v in values if isinstance(v, str))

    def set_owner(self, username, user_id):
        self._owner_name = username
        self._owner_id = user_id

    def show_secret(self, label, value, kept_at):
        """Give a generated secret to the user who started the task, once.

        It goes to that user's own socket room and never into the stored log;
        the log only says where the value is kept for later.
        """
        self.add_secret(value)
        if _socketio and self._owner_id is not None:
            _socketio.emit(
                "task_secret",
                {"task_id": self._task_id, "label": label, "value": value},
                room=user_room(self._owner_id),
            )
            self.log(f"{label} was shown once to {self._owner_name}. It is kept in {kept_at}.")
        else:
            self.log(f"{label} was generated. It is kept in {kept_at}.")

    @property
    def task_id(self):
        return self._task_id

    def log(self, message):
        if message is None:
            return

        self._check_cancelled()
        if datetime.utcnow() - self._start_time > self._timeout:
            raise TimeoutError(f"Task timed out after {self._timeout}")

        self._force_log(message)

    def _check_cancelled(self):
        requested_by = _signals.cancelled_by(self._task_id)
        if requested_by:
            raise TaskCancelled(requested_by)

    def warning(self, message):
        self._force_log(message, level="warning")

    def error(self, message):
        """Log an error message, mark task as failed, and raise TaskError to stop execution."""
        self._force_log(message, level="error")
        raise TaskError(message)

    def _force_log(self, message, level="info"):
        """Log a message without checking timeout. Used internally for error messages."""
        if message is None:
            return

        message = redact(str(message), self._secrets)
        self._sequence += 1
        log_entry = TaskLog(
            task_id=self._task_id,
            sequence=self._sequence,
            message=message,
            level=level,
        )
        self._db.session.add(log_entry)
        self._db.session.commit()

        if _socketio:
            _socketio.emit(
                "task_log",
                {"task_id": self._task_id, "message": message, "sequence": self._sequence,
                 "level": level, "timestamp": datetime.utcnow().isoformat()},
                room=self._room,
            )

    def confirm(self, question, timeout=300):
        value = self._request_input("confirm", question, timeout)
        return value in (True, "true", "yes", "1")

    def prompt(self, question, timeout=300):
        return self._request_input("prompt", question, timeout)

    def _request_input(self, input_type, question, timeout):
        question = redact(str(question), self._secrets)
        request_id = str(uuid.uuid4())
        _signals.open_request(
            self, {"request_id": request_id, "type": input_type, "question": question}
        )

        # Update task status
        task = self._db.session.get(Task, self._task_id)
        task.status = TaskStatus.WAITING_FOR_INPUT
        self._db.session.commit()

        # Log the question
        self.log(f"[INPUT REQUEST] {question}")

        # Emit request to clients
        if _socketio:
            _socketio.emit(
                "task_input_request",
                {
                    "task_id": self._task_id,
                    "request_id": request_id,
                    "type": input_type,
                    "question": question,
                },
                room=self._room,
            )

        # Block until response or timeout
        answered, value = _signals.wait(self, request_id, timeout)
        _signals.close_request(self, request_id)
        if not answered:
            raise TimeoutError(f"Input request timed out after {timeout}s")

        # A cancel request wakes this wait with a None value — abort instead
        # of handing that None to the task as if the user answered.
        self._check_cancelled()

        # Restore running status
        task = self._db.session.get(Task, self._task_id)
        task.status = TaskStatus.RUNNING
        self._db.session.commit()

        return value

    def receive_input(self, request_id, value):
        if request_id in self._pending_inputs:
            self._pending_inputs[request_id]["value"] = value
            self._pending_inputs[request_id]["event"].set()


class CliTaskContext:
    """TaskContext for CLI usage — prints to terminal, uses click for input."""

    def __init__(self):
        try:
            import click
            self._click = click
        except ImportError:
            self._click = None

    def log(self, message):
        if message is None:
            return
        message = str(message)
        if self._click:
            self._click.echo(message)
        else:
            print(message)

    def warning(self, message):
        message = str(message)
        if self._click:
            self._click.secho(message, fg="yellow")
        else:
            print(f"WARNING: {message}")

    def error(self, message):
        """Log an error message and raise TaskError to stop execution."""
        message = str(message)
        if self._click:
            self._click.secho(message, fg="red", bold=True)
        else:
            print(f"ERROR: {message}")
        raise TaskError(message)

    def add_secret(self, *values):
        pass

    def set_owner(self, username, user_id):
        pass

    def show_secret(self, label, value, kept_at):
        # The operator at the terminal is the one who started it
        self.log(f"{label}: {value}  (also kept in {kept_at})")

    def confirm(self, question, timeout=300):
        if self._click:
            return self._click.confirm(question)
        return input(f"{question} [y/N]: ").strip().lower() in ("y", "yes")

    def prompt(self, question, timeout=300):
        if self._click:
            return self._click.prompt(question)
        return input(f"{question}: ")


# Keyword arguments whose string values are secrets (some_token=...). The device
# login is always masked.
_SECRET_ARG_NAME = re.compile(r"(?i)(password|passwd|secret|token|_pw$)")


def _collect_secrets(db, task, args, kwargs):
    """Every secret a task is handed, so its log can mask them."""
    from ..models import setting

    for name, value in kwargs.items():
        if isinstance(value, str) and _SECRET_ARG_NAME.search(name):
            yield value
    for arg in args:
        password = getattr(arg, "password", None)  # DeviceConnection
        if isinstance(password, str):
            yield password
    yield setting.get(setting.SSH_PASSWORD)


def _owner_id(app, username):
    try:
        user = app.appbuilder.sm.find_user(username=username)
    except Exception:
        logger.warning("Could not look up task owner %s", username, exc_info=True)
        return None
    return user.id if user else None


def run_task(app, db, task_id, func, args=(), kwargs=None, on_fail=None):
    kwargs = kwargs or {}
    thread = threading.Thread(
        target=_run_task_thread,
        args=(app, db, task_id, func, args, kwargs, on_fail),
        daemon=True,
    )
    thread.start()


def enqueue(task_id, job_name, params):
    """Run job ``job_name`` (app/jobs.py) for an existing Task: in the Celery worker
    when Redis is configured, else in a thread of this process. Only the name,
    the task id and the JSON-safe params travel (no secrets: see app/jobs.py)."""
    from flask import current_app

    from .. import db

    if current_app.config.get("REDIS_URL"):
        from ..worker import celery

        task = db.session.get(Task, task_id)
        soft, hard = time_limits(task.task_name if task else job_name)
        result = celery.send_task("vep_console.run_job", args=[task_id, job_name, params],
                                  soft_time_limit=soft, time_limit=hard)
        if task is not None:
            task.celery_id = result.id
            db.session.commit()
        return
    from ..jobs import JOBS

    job = JOBS[job_name]
    run_task(current_app._get_current_object(), db, task_id, job.func,
             kwargs=params, on_fail=job.on_fail)


def execute_job(app, db, task_id, job_name, params):
    """Run a job in the calling process (the worker's side of enqueue)."""
    from ..jobs import JOBS

    job = JOBS[job_name]
    _run_task_thread(app, db, task_id, job.func, (), params, job.on_fail)


def _handle_on_fail(on_fail, ctx, args, kwargs):
    """Run the on_fail callback if provided. Never raises."""
    if on_fail is None:
        return
    try:
        ctx._start_time = datetime.utcnow()
        on_fail(*args, **kwargs)
    except TaskError:
        ctx._force_log("on_fail handler failed.", level="error")
    except Exception as e:
        logger.exception("on_fail callback failed")
        ctx._force_log(f"on_fail handler failed: {e}", level="error")


def _run_task_thread(app, db, task_id, func, args, kwargs, on_fail=None):
    """Run a task; whatever it changes is credited to whoever started it in the
    audit trail ("alice (task 12)"). Reset afterwards: a worker process runs one
    task after another."""
    from ..audit import acting_as

    with app.app_context():
        task = db.session.get(Task, task_id)
        actor = f"{task.triggered_by if task else 'unknown'} (task {task_id})"
    with acting_as(actor):
        _run_task_body(app, db, task_id, func, args, kwargs, on_fail)


def _run_task_body(app, db, task_id, func, args, kwargs, on_fail=None):
    with app.app_context():
        task = db.session.get(Task, task_id)
        if task is None or task.status != TaskStatus.PENDING:
            # Cleared or reaped while it waited in the queue: don't run it after all.
            logger.warning("Task %s is %s, not pending: not running it", task_id,
                           task.status.value if task else "gone")
            return
        task.status = TaskStatus.RUNNING
        task.started_at = datetime.utcnow()  # its timeout counts from here, not the queue
        db.session.commit()

        timeout = get_task_timeout(task.task_name)
        ctx = TaskContext(app, db, task_id, timeout=timeout)
        ctx.add_secret(*_collect_secrets(db, task, args, kwargs))
        ctx.set_owner(task.triggered_by, _owner_id(app, task.triggered_by))
        call_kwargs = dict(kwargs)
        call_kwargs["ctx"] = ctx

        room = f"task_{task_id}"

        try:
            ctx._check_cancelled()  # cancelled while still PENDING
            func(*args, **call_kwargs)
            task = db.session.get(Task, task_id)
            if datetime.utcnow() - ctx._start_time > timeout:
                raise TimeoutError(f"Task timed out after {timeout}")
            task.status = TaskStatus.SUCCESS
        except TaskCancelled as e:
            # Deliberately no on_fail: the user chose to stop, so don't kick
            # off a rollback flow behind their back. Steps already applied stay.
            task = db.session.get(Task, task_id)
            ctx._force_log(f"Task cancelled by {e}. Steps already applied are not rolled back.", level="warning")
            task.status = TaskStatus.CANCELLED
        except SoftTimeLimitExceeded:
            ctx._force_log(f"Stopped: still running {timeout + SOFT_GRACE} after it started "
                           f"(its timeout is {timeout}); a command on the host may hang. "
                           "Steps already applied are not rolled back.", level="error")
            task = db.session.get(Task, task_id)
            _handle_on_fail(on_fail, ctx, args, call_kwargs)
            task.status = TaskStatus.ERROR
        except TaskError:
            # Already logged by ctx.error() — just set status
            task = db.session.get(Task, task_id)
            _handle_on_fail(on_fail, ctx, args, call_kwargs)
            task.status = TaskStatus.ERROR
        except Exception as e:
            logger.exception(f"Task {task_id} failed")
            # Log error without timeout check (force log)
            ctx._force_log(str(e), level="error")
            task = db.session.get(Task, task_id)
            _handle_on_fail(on_fail, ctx, args, call_kwargs)
            task.status = TaskStatus.ERROR

        with db.session.no_autoflush:  # what the database says now, not this session
            current = db.session.query(Task.status).filter(Task.id == task_id).scalar()
        if current in (TaskStatus.RUNNING, TaskStatus.WAITING_FOR_INPUT):
            task.finished_at = datetime.utcnow()
        else:  # cleared by hand or reaped meanwhile: that verdict stands
            db.session.rollback()
            task = db.session.get(Task, task_id)
        db.session.commit()

        # Clean up any pending input/cancel requests
        _signals.clear(task_id)

        if _socketio:
            _socketio.emit("task_complete", {"task_id": task_id, "status": task.status.value}, room=room)


def mark_interrupted(app, db):
    """Mark the tasks a stopped worker left RUNNING or WAITING_FOR_INPUT as ERROR.

    Called when the (single) worker starts: nothing can still be running them.
    PENDING tasks are left alone; they are still queued and will run.
    """
    with app.app_context():
        tasks = (
            db.session.query(Task)
            .filter(Task.status.in_([TaskStatus.RUNNING, TaskStatus.WAITING_FOR_INPUT]))
            .all()
        )
        for task in tasks:
            logger.warning("Task %s (%s) was interrupted by a worker restart",
                           task.id, task.task_name)
            _signals.clear(task.id)
            task.status = TaskStatus.ERROR
            task.finished_at = datetime.utcnow()
            db.session.add(TaskLog(
                task_id=task.id,
                sequence=len(task.logs) + 1,
                message="Interrupted: the worker restarted while this task ran. Steps already "
                        "applied are not rolled back; check the device before running it again.",
                level="error",
            ))
            if _socketio:
                _socketio.emit("task_complete",
                               {"task_id": task.id, "status": TaskStatus.ERROR.value},
                               room=f"task_{task.id}")
        if tasks:
            db.session.commit()
        return len(tasks)


def stop_process(task):
    """Revoke the task's Celery message: dropped when still queued, and the worker
    process running it is killed (the pool starts a new one, so the slot is free again).
    Best effort: False when there is nothing to revoke or the broker can't be reached."""
    from flask import current_app

    if not task.celery_id or not current_app.config.get("REDIS_URL"):
        return False
    try:
        from ..worker import celery

        celery.control.revoke(task.celery_id, terminate=True, signal="SIGKILL")
        return True
    except Exception:
        logger.warning("Could not revoke task %s (%s)", task.id, task.celery_id, exc_info=True)
        return False


def _close(db, task, status, message):
    """Finish an unfinished task from outside it (the reaper, Clear)."""
    request_task_cancel(task.id, "vep-console")  # stops it at its next log line, too
    stop_process(task)
    task.status = status
    task.finished_at = datetime.utcnow()
    last = max((log.sequence for log in task.logs), default=0)
    db.session.add(TaskLog(task_id=task.id, sequence=last + 1, message=message,
                           level="error" if status == TaskStatus.ERROR else "warning"))
    if _socketio:
        _socketio.emit("task_complete", {"task_id": task.id, "status": status.value},
                       room=f"task_{task.id}")


def clear_task(db, task, username):
    """Tasks -> Clear: stop an unfinished task by hand, running or not. False when it
    had already finished."""
    if task.status not in UNFINISHED:
        return False
    was = task.status.value.replace("_", " ")
    _close(db, task, TaskStatus.CANCELLED,
           f"Cleared by {username} while {was}: stopped and its worker process killed. "
           "Steps already applied are not rolled back; check the host before running it "
           "again.")
    db.session.commit()
    return True


def stale_reason(task, now):
    """Why the reaper ends this task, or None. PENDING: never got a worker within its
    timeout (the worker is full of stuck jobs, or not running). RUNNING: past its hard
    time limit, so the worker should have killed it already."""
    if not task.started_at:
        return None
    timeout = get_task_timeout(task.task_name)
    age = now - task.started_at
    if task.status == TaskStatus.PENDING and age > timeout:
        return (f"ERROR: never started within {timeout}: no worker took it (all busy, or "
                "the worker isn't running). Start it again when the queue is clear.")
    if task.status == TaskStatus.RUNNING and age > timeout + SOFT_GRACE + KILL_AFTER + REAP_AFTER:
        return f"ERROR: Task timed out after {timeout}; its worker process was stopped."
    return None


_last_reap = {"at": None}
WEB_REAP_SECONDS = 30


def reap_stale_tasks(app, db, throttle=False):
    """End tasks stuck PENDING or RUNNING past their limits (stale_reason). Beat runs
    it every minute on the worker; the Tasks page runs it too (``throttle``: at most
    every WEB_REAP_SECONDS per process), as a worker full of stuck jobs never gets to
    the scheduled one. Waiting for input is left alone: that wait has its own timeout."""
    now = datetime.utcnow()
    if throttle:
        if _last_reap["at"] and (now - _last_reap["at"]).total_seconds() < WEB_REAP_SECONDS:
            return 0
        _last_reap["at"] = now
    # In a request (the Tasks page) its own context: a new one would end the request's
    # database session when it closes.
    with contextlib.nullcontext() if has_app_context() else app.app_context():
        candidates = (db.session.query(Task)
                      .filter(Task.status.in_([TaskStatus.PENDING, TaskStatus.RUNNING]))
                      .all())
        reaped = 0
        for task in candidates:
            reason = stale_reason(task, now)
            if reason is None:
                continue
            logger.warning("Reaping stale task %s (%s, %s)", task.id, task.task_name,
                           task.status.value)
            _close(db, task, TaskStatus.ERROR, reason)
            reaped += 1
        if reaped:
            db.session.commit()
        return reaped
