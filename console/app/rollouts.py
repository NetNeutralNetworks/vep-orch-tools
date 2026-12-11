"""Rollouts: one action on several devices, a batch at a time.

The batches are 1 device, then 5, then 30 at a time (as ``serial: 1, 5, 30`` in the
playbooks), so a bad update stops at one device. Within the order, cluster
secondaries go before standalone devices and primaries last, and the two members of
a cluster are never in the same batch. When a batch has a failure the rollout halts: the
next batches are not started.

Beat calls ``advance_all`` every few seconds (app/worker.py); that is the only place
batches are started, under a row lock, so two processes never start the same one.
"""
import logging
from datetime import datetime

from . import actions, db
from .audit import log_audit
from .helpers import task_runner
from .jobs import start_job
from .models.device import Device
from .models.rollout import Rollout, RolloutHost, RolloutStatus
from .models.task import TaskStatus

logger = logging.getLogger(__name__)

BATCH_SIZES = (1, 5, 30)
FAILED = (TaskStatus.ERROR, TaskStatus.CANCELLED)
_ROLE_ORDER = {"secondary": 0, "standalone": 1, "primary": 2}


def plan(devices, action_id, params, *, batched=True, secondaries_first=True):
    """[(device, batch, skip_reason)]: batch 0 with a reason for devices the
    pre-check rules out, else the batch the device runs in."""
    if secondaries_first:
        devices = sorted(devices, key=lambda d: (_ROLE_ORDER[d.cluster_role], d.name))
    result, batch, room, clusters = [], 1, BATCH_SIZES[0], set()
    for device in devices:
        reason = actions.precheck(action_id, device, params)
        if reason:
            result.append((device, 0, reason))
            continue
        if not batched:
            result.append((device, 1, None))
            continue
        cluster = device.cluster_name if device.cluster_role != "standalone" else None
        # A full batch, or one that already holds the other member of this cluster.
        if room == 0 or (cluster and cluster in clusters):
            batch += 1
            room = BATCH_SIZES[min(batch, len(BATCH_SIZES)) - 1]
            clusters = set()
        result.append((device, batch, None))
        room -= 1
        if cluster:
            clusters.add(cluster)
    return result


def create(action_id, device_ids, params, user, *, batched=True, secondaries_first=True):
    """Record the rollout; beat starts its first batch within seconds. None when the
    pre-check leaves no device to run on."""
    devices = db.session.query(Device).filter(Device.id.in_(device_ids)).all()
    planned = plan(devices, action_id, params, batched=batched,
                   secondaries_first=secondaries_first)
    if not any(batch for _, batch, _ in planned):
        return None
    rollout = Rollout(action=action_id, params=params, created_by=user, batch=1,
                      status=RolloutStatus.RUNNING)
    db.session.add(rollout)
    for position, (device, batch, reason) in enumerate(planned):
        rollout.hosts.append(RolloutHost(device_id=device.id, position=position, batch=batch,
                                         skip_reason=reason))
    db.session.commit()
    log_audit("rollout.start", object_type="rollout", object_id=rollout.id,
              object_label=actions.ACTIONS[action_id].name,
              changes={"params": params, "batched": batched,
                       "devices": [d.name for d, batch, _ in planned if batch],
                       "skipped": {d.name: reason for d, batch, reason in planned
                                   if not batch}},
              actor=user, commit=True)
    return rollout


def _finish(rollout, status):
    rollout.status = status
    rollout.finished_at = datetime.utcnow()
    log_audit(f"rollout.{status.value}", object_type="rollout", object_id=rollout.id,
              object_label=actions.ACTIONS[rollout.action].name, actor="system")


def advance(rollout):
    """Start the current batch's tasks; when they have all ended, move on or finish."""
    current = [h for h in rollout.hosts if h.batch == rollout.batch]
    for host in current:
        if host.task_id is None:
            task = start_job(rollout.action, device_id=host.device_id, rollout_id=rollout.id,
                             triggered_by=rollout.created_by, **(rollout.params or {}))
            host.task_id = task.id
    db.session.flush()
    statuses = [h.task.status for h in current]
    if any(s in task_runner.UNFINISHED for s in statuses):
        return
    if rollout.stop_on_failure and any(s in FAILED for s in statuses):
        _finish(rollout, RolloutStatus.HALTED)
    elif rollout.batch >= max(h.batch for h in rollout.hosts):
        _finish(rollout, RolloutStatus.SUCCESS)
    else:
        rollout.batch += 1
        advance(rollout)


def advance_all(app):
    with app.app_context():
        ids = [row[0] for row in db.session.query(Rollout.id)
               .filter(Rollout.status == RolloutStatus.RUNNING)]
        for rollout_id in ids:
            try:
                rollout = (db.session.query(Rollout).filter(Rollout.id == rollout_id)
                           .with_for_update().one())
                if rollout.status == RolloutStatus.RUNNING:
                    advance(rollout)
                db.session.commit()
            except Exception:
                db.session.rollback()
                logger.exception("Could not advance rollout %s", rollout_id)
        return len(ids)


def stop(rollout, user):
    """Start no further batches and ask the running tasks to stop at their next step."""
    if rollout.status != RolloutStatus.RUNNING:
        return False
    for host in rollout.hosts:
        if host.task is not None and host.task.status in task_runner.UNFINISHED:
            task_runner.request_task_cancel(host.task_id, requested_by=user)
    rollout.status = RolloutStatus.STOPPED
    rollout.finished_at = datetime.utcnow()
    log_audit("rollout.stop", object_type="rollout", object_id=rollout.id,
              object_label=actions.ACTIONS[rollout.action].name, actor=user)
    db.session.commit()
    return True


def summary(rollout):
    """Counts for the list and the page."""
    live = [h for h in rollout.hosts if h.batch]
    done = sum(1 for h in live if h.task and h.task.status == TaskStatus.SUCCESS)
    failed = sum(1 for h in live if h.task and h.task.status in FAILED)
    return {"total": len(live), "done": done, "failed": failed,
            "skipped": len(rollout.hosts) - len(live),
            "percent": round(100 * (done + failed) / len(live)) if live else 100}
