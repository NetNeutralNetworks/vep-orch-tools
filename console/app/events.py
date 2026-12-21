"""Socket.IO: a task's live log. From nc-inflator, without operator prompts (no job
here asks a question)."""
import logging

from flask import request
from flask_login import current_user
from flask_socketio import emit, join_room

from .helpers.task_runner import user_room
from .models.task import Task, TaskLog

logger = logging.getLogger(__name__)

# At most this many lines replay on joining a task; the task page offers the whole
# log as a download.
REPLAY_LINES = 2000


def log_line(log):
    return {"sequence": log.sequence, "message": log.message, "level": log.level,
            "timestamp": log.timestamp.isoformat() if log.timestamp else None}


def replay(db, task_id, after=0):
    """The stored lines after sequence ``after`` (the last ``REPLAY_LINES``), and how
    many earlier ones were left out."""
    query = db.session.query(TaskLog).filter(TaskLog.task_id == task_id,
                                             TaskLog.sequence > after)
    total = query.count()
    logs = (query.order_by(TaskLog.sequence.desc()).limit(REPLAY_LINES).all())[::-1]
    return [log_line(log) for log in logs], total - len(logs)


def _allowed(permission, view):
    """FAB's has_access reads g.user, which Socket.IO handlers don't get; ask the
    security manager with current_user."""
    if not current_user.is_authenticated:
        return False
    from . import appbuilder

    return appbuilder.sm._has_view_access(current_user, permission, view)


def register_events(socketio, db):
    @socketio.on("connect")
    def handle_connect(auth=None):
        # The session cookie is the only credential: no anonymous sockets.
        if not current_user.is_authenticated:
            return False
        join_room(user_room(current_user.id))

    # The only disconnect handler: Socket.IO keeps one per event, so a second
    # registration elsewhere would silently replace this one.
    @socketio.on("disconnect")
    def handle_disconnect(*_args):
        from . import live, shell

        shell.end(request.sid)
        live.forget(request.sid)

    @socketio.on("join_task")
    def handle_join_task(data):
        task_id = data.get("task_id")
        if not task_id or not _allowed("can_show", "TasksView"):
            return
        join_room(f"task_{task_id}")
        # What is stored, in one message; a line logged meanwhile also arrives live
        # and the page drops it by sequence (static/js/task-log.js).
        try:
            after = int(data.get("after") or 0)
        except (TypeError, ValueError):
            after = 0
        lines, skipped = replay(db, task_id, after)
        emit("task_log_batch", {"task_id": task_id, "lines": lines, "skipped": skipped})
        task = db.session.get(Task, task_id)
        if task and task.finished_at is not None:
            emit("task_complete", {"task_id": task_id, "status": task.status.value})
