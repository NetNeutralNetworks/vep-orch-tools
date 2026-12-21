"""Fleet: every VEP on this orchestration server, one device, and Run action.

Running an action is two steps on purpose. ``/fleet/action`` (GET) shows what would
happen: the pre-check per device and the order of the batches. ``/fleet/run`` (POST)
starts it: a task for one device, a rollout for several (app/rollouts.py). An action
that interrupts service also wants the number of devices typed in.
"""
from datetime import datetime

from flask import abort, flash, g, redirect, request, url_for
from flask_appbuilder import BaseView, expose, has_access, permission_name

from .. import actions, appbuilder, db, live, rollouts
from ..helpers import ssh
from ..jobs import start_job
from ..models.device import Device
from ..models.task import Task

FILTERS = {
    "all": "All devices",
    "attention": "Need attention",
    "outdated": "Older ncubed version",
    "patches": "Pending Ubuntu patches",
}


def _latest():
    found = actions.versions()
    return found[0]["version"] if found else None


def _matches(device, key, latest):
    if key == "attention":
        return not device.reachable or device.orch_status not in (None, "FULL") or bool(
            device.facts_error)
    if key == "outdated":
        return bool(latest and device.ncubed_version and device.ncubed_version != latest)
    if key == "patches":
        return bool(device.pending_updates) or bool(device.reboot_required)
    return True


def _ids(raw):
    try:
        return [int(x) for x in raw if str(x).strip()]
    except ValueError:
        abort(400)


def _params(source):
    """The action's own parameters from a form or query string: JSON-safe, no secrets."""
    action_id = source.get("action") or "update_ncubed"
    if action_id not in actions.ACTIONS:
        abort(400)
    params = {}
    if action_id == "update_ncubed":
        known = [v["version"] for v in actions.versions()]
        params["version"] = source.get("version") if source.get("version") in known else (
            known[0] if known else None)
    if action_id == "upgrade_packages":
        params["reboot"] = source.get("reboot") in ("1", "on", "true")
    return action_id, params


class FleetView(BaseView):
    route_base = "/fleet"
    default_view = "index"

    def _devices(self):
        return (db.session.query(Device).filter(Device.removed_at.is_(None))
                .order_by(Device.hostname, Device.address).all())

    @expose("/")
    @has_access
    def index(self):
        devices, latest = self._devices(), _latest()
        key = request.args.get("filter", "all")
        key = key if key in FILTERS else "all"
        q = (request.args.get("q") or "").strip().lower()
        counts = {k: sum(1 for d in devices if _matches(d, k, latest)) for k in FILTERS}
        shown = [d for d in devices if _matches(d, key, latest) and (
            not q or q in " ".join(filter(None, [d.hostname, d.address, d.serial,
                                                 d.cluster_name])).lower())]
        return self.render_template("fleet.html", title="Fleet", devices=shown, counts=counts,
                                    filters=FILTERS, filter=key, q=request.args.get("q", ""),
                                    latest=latest, now=datetime.utcnow())

    @expose("/<int:device_id>")
    @has_access
    def show(self, device_id):
        device = db.session.get(Device, device_id) or abort(404)
        tasks = (db.session.query(Task).filter(Task.device_id == device.id)
                 .order_by(Task.started_at.desc()).limit(15).all())
        return self.render_template("device.html", title=device.name, device=device,
                                    fingerprint=ssh.line_fingerprint(device.ssh_host_key),
                                    tasks=tasks, actions=actions.ACTIONS.values(),
                                    log_services=list(live.SERVICE_LOGS),
                                    log_lines=live.LOG_LINES,
                                    latest=_latest(), now=datetime.utcnow(),
                                    crumbs=[("Fleet", url_for("FleetView.index"))])

    @expose("/<int:device_id>/shell")
    @has_access
    def shell(self, device_id):
        """The terminal page. The shell itself opens over Socket.IO (app/shell.py),
        which checks can_shell again."""
        device = db.session.get(Device, device_id) or abort(404)
        if device.removed_at:
            abort(404)
        return self.render_template(
            "device_shell.html", title=f"Shell on {device.name}", device=device,
            crumbs=[("Fleet", url_for("FleetView.index")),
                    (device.name, url_for("FleetView.show", device_id=device.id))])

    @expose("/<int:device_id>/refresh", methods=["POST"])
    @has_access
    def refresh(self, device_id):
        device = db.session.get(Device, device_id) or abort(404)
        task = start_job("collect_status", device_id=device.id, triggered_by=g.user.username)
        return redirect(url_for("TasksView.show", task_id=task.id))

    @expose("/action")
    @has_access
    @permission_name("run")
    def action(self):
        """Step 1: choose the action and see the pre-check. Changes nothing."""
        ids = _ids(request.args.getlist("id"))
        devices = db.session.query(Device).filter(Device.id.in_(ids)).all() if ids else []
        if not devices:
            flash("Tick at least one device first.", "warning")
            return redirect(url_for("FleetView.index"))
        action_id, params = _params(request.args)
        batched = request.args.get("batched", "1") == "1"
        ordered = request.args.get("ordered", "1") == "1"
        planned = rollouts.plan(devices, action_id, params, batched=batched,
                                secondaries_first=ordered)
        will_run = sum(1 for _, batch, _ in planned if batch)
        return self.render_template(
            "run_action.html", title="Run action", crumbs=[("Fleet", url_for("FleetView.index"))],
            ids=ids, action=actions.ACTIONS[action_id], actions=actions.ACTIONS.values(),
            params=params, versions=actions.versions(), planned=planned, will_run=will_run,
            skipped=len(planned) - will_run, batched=batched, ordered=ordered,
            multiple=len(devices) > 1, high=actions.HIGH)

    @expose("/run", methods=["POST"])
    @has_access
    def run(self):
        """Step 2: start it."""
        ids = _ids(request.form.getlist("id"))
        action_id, params = _params(request.form)
        batched = request.form.get("batched") == "1"
        ordered = request.form.get("ordered") == "1"
        devices = db.session.query(Device).filter(Device.id.in_(ids)).all() if ids else []
        planned = rollouts.plan(devices, action_id, params, batched=batched,
                                secondaries_first=ordered)
        runnable = [device for device, batch, _ in planned if batch]
        back = url_for("FleetView.action", id=ids, action=action_id, batched=int(batched),
                       ordered=int(ordered), **params)
        if not runnable:
            flash("The pre-check leaves no device to run this on.", "warning")
            return redirect(back)
        # The count is checked again here: the pre-check may have changed since the page.
        if (actions.ACTIONS[action_id].risk == actions.HIGH
                and request.form.get("confirm", "").strip() != str(len(runnable))):
            flash(f"Type the number of devices ({len(runnable)}) to confirm.", "danger")
            return redirect(back)
        if len(devices) == 1:
            task = start_job(action_id, device_id=runnable[0].id,
                             triggered_by=g.user.username, **params)
            return redirect(url_for("TasksView.show", task_id=task.id))
        rollout = rollouts.create(action_id, ids, params, g.user.username, batched=batched,
                                  secondaries_first=ordered)
        return redirect(url_for("RolloutsView.show", rollout_id=rollout.id))


appbuilder.add_view(FleetView, "Fleet", icon="fa-server")
