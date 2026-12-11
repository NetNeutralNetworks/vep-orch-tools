"""Logs -> Tasks: every task, by status. From nc-inflator.

Running is pending or running; failed is an error in the last 24 hours. The list
refreshes itself; each row opens the task's page (/tasks/<id>) with its log, live
while it runs (static/js/task-log.js).

Stop asks a task to end at its next step. Admins can also Clear an unfinished task:
it is marked cancelled and its worker process killed (task_runner.clear_task).
Opening the list also runs the reaper, which a worker full of stuck jobs can't.
"""
from datetime import datetime, timedelta

from flask import Response, abort, current_app, flash, g, jsonify, redirect, request, url_for
from flask_appbuilder import BaseView, expose, has_access

from .. import appbuilder, db
from ..audit import log_audit
from ..helpers import task_runner
from ..models.device import Device
from ..models.task import Task, TaskLog, TaskStatus

RECENT_DAYS = 30
RUNNING = (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.WAITING_FOR_INPUT)
STATUSES = {"running": "Running", "failed": "Failed, last 24 h", "all": f"Last {RECENT_DAYS} days"}
LIMIT = 200


def tasks_query(status):
    query = db.session.query(Task, Device).outerjoin(Device, Device.id == Task.device_id)
    now = datetime.utcnow()
    if status == "running":
        query = query.filter(Task.status.in_(RUNNING))
    elif status == "failed":
        query = query.filter(Task.status == TaskStatus.ERROR,
                             Task.started_at >= now - timedelta(days=1))
    else:
        query = query.filter(Task.started_at >= now - timedelta(days=RECENT_DAYS))
    return query.order_by(Task.started_at.desc(), Task.id.desc())


class TasksView(BaseView):
    route_base = "/tasks"
    default_view = "index"

    def _filters(self):
        status = request.args.get("status", "all")
        status = status if status in STATUSES else "all"
        return status, tasks_query(status).limit(LIMIT).all()

    @expose("/")
    @has_access
    def index(self):
        task_runner.reap_stale_tasks(current_app, db, throttle=True)
        status, rows = self._filters()
        return self.render_template("tasks.html", title="Tasks", heading=STATUSES[status],
                                    rows=rows, status=status, statuses=STATUSES, limit=LIMIT)

    @expose("/rows")
    @has_access
    def rows(self):
        """The list's rows again, for its refresh."""
        task_runner.reap_stale_tasks(current_app, db, throttle=True)
        status, rows = self._filters()
        return self.render_template("tasks_rows.html", rows=rows, status=status)

    def _task(self, task_id):
        return db.session.get(Task, task_id) or abort(404)

    @expose("/<int:task_id>")
    @has_access
    def show(self, task_id):
        task = self._task(task_id)
        device = db.session.get(Device, task.device_id) if task.device_id else None
        lines = db.session.query(TaskLog).filter(TaskLog.task_id == task.id).count()
        return self.render_template("task.html", title=f"Task #{task.id}", task=task,
                                    device=device, lines=lines, running=task.status in RUNNING,
                                    crumbs=[("Tasks", url_for("TasksView.index"))])

    @expose("/<int:task_id>/cancel", methods=["POST"])
    @has_access
    def cancel(self, task_id):
        """Ask a task to stop at its next step; it can't be interrupted mid-command."""
        task = self._task(task_id)
        if task.status not in RUNNING:
            return jsonify({"error": f"Task already finished ({task.status.value})"}), 409
        task_runner.request_task_cancel(task.id, requested_by=g.user.username)
        log_audit("task.cancel", object_type="task", object_id=task.id,
                  object_label=task.task_name, commit=True)
        return jsonify({"task_id": task.id, "cancel_requested": True})

    def _clear(self, task):
        if not task_runner.clear_task(db, task, g.user.username):
            return False
        log_audit("task.clear", object_type="task", object_id=task.id,
                  object_label=task.task_name, changes={"status": "cancelled"}, commit=True)
        return True

    @expose("/<int:task_id>/clear", methods=["POST"])
    @has_access
    def clear(self, task_id):
        """Stop one unfinished task by hand (it may be stuck, or waiting in the queue)."""
        task = self._task(task_id)
        if not self._clear(task):
            return jsonify({"error": f"Task #{task.id} has already finished."}), 409
        return jsonify({"task_id": task.id, "status": task.status.value})

    @expose("/clear_running", methods=["POST"])
    @has_access
    def clear_running(self):
        """Clear every unfinished task the Running list shows."""
        tasks = [task for task, _ in tasks_query("running").all()]
        cleared = sum(1 for task in tasks if self._clear(task))
        flash(f"Cleared {cleared} unfinished task(s).", "info")
        return redirect(url_for("TasksView.index", status="running"))

    @expose("/<int:task_id>/log.txt")
    @has_access
    def log(self, task_id):
        """The whole log as text: time (UTC), level, message."""
        task = self._task(task_id)
        logs = (db.session.query(TaskLog).filter(TaskLog.task_id == task.id)
                .order_by(TaskLog.sequence))
        text = "".join(
            f"{log.timestamp:%Y-%m-%d %H:%M:%S} {log.level.upper():7} {log.message}\n"
            if log.timestamp else f"{'':19} {log.level.upper():7} {log.message}\n"
            for log in logs)
        name = f"task-{task.id}-{task.task_name}.log"
        return Response(text, mimetype="text/plain",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})


appbuilder.add_view(TasksView, "Tasks", icon="fa-tasks", category="Logs",
                    category_icon="fa-history")
