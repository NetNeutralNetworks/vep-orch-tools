"""Every task the console runs, by name, with JSON-safe parameters only.

The web starts a job with ``start_job(name, device_id=…, **params)``; it runs in the
Celery worker (app/worker.py), the only process that reaches the devices. A job opens
its own SSH connection and reads the device login from the database inside the
worker: **never pass a secret as a parameter** (they travel through Redis in plain
text).

A job is called as ``job(device_id=…, ctx=…, **params)``. These take over from the
Ansible playbooks and scripts in this repo; app/actions.py says which.
"""
from __future__ import annotations

import json
import logging
import shlex
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import paramiko
import yaml
from flask import current_app

from . import db
from .audit import log_audit
from .helpers import ssh
from .helpers.connection import CommandFailed, DeviceConnection
from .models import setting
from .models.device import Device
from .models.task import Task, TaskStatus

logger = logging.getLogger(__name__)

SERVICES = ("ncubed-network", "ncubed-callhome", "ncubed-monitoring", "ncubed-watchdog")


@dataclass(frozen=True)
class Job:
    func: Callable
    on_fail: Callable | None = None


JOBS: dict[str, Job] = {}


def job(name, on_fail=None):
    def register(func):
        JOBS[name] = Job(func, on_fail)
        return func
    return register


# ------------------------------------------------------------------ helpers

def _device(device_id) -> Device:
    device = db.session.get(Device, device_id)
    if device is None:
        raise ValueError(f"No device with id {device_id}")
    return device


def _connect(device_id, ctx=None) -> DeviceConnection:
    device = _device(device_id)
    user, password = setting.get(setting.SSH_USER), setting.get(setting.SSH_PASSWORD)
    if not user or not password:
        raise ValueError("The device login is not set (Configuration -> Device login).")
    if ctx:
        ctx.add_secret(password)
    return DeviceConnection(device.address, user, password, pinned_key=device.ssh_host_key,
                            on_new_key=None if device.ssh_host_key else device.record_host_key)


def run_detached(device_id, command, ctx, *, netns=False):
    """Run a long command as root so that it survives the SSH session: an update
    restarts the network under it. Its output is followed into the task log; when the
    connection drops the job reconnects and carries on. Returns the exit code."""
    workdir = f"/tmp/vep-console-{ctx.task_id}"  # noqa: S108 (on the device)
    conn = _connect(device_id, ctx)
    try:
        inner = f"bash -c {shlex.quote(command)}"
        if netns:
            inner = f"ip netns exec {shlex.quote(conn.active_netns())} {inner}"
        script = f"{inner}; echo $? > {workdir}/exit"
        ctx.log(f"$ {command}")
        conn.run(f"mkdir -p {workdir} && (setsid nohup bash -c {shlex.quote(script)} "
                 f"> {workdir}/log 2>&1 < /dev/null &)", sudo=True, quiet=True)
        seen, lost = 0, False
        while True:
            try:
                if conn is None:
                    conn = _connect(device_id, ctx)
                    if lost:
                        ctx.log("Connected again.")
                        lost = False
                exit_code = conn.run(f"cat {workdir}/exit 2>/dev/null", check=False,
                                     quiet=True).strip()
                lines = conn.run(f"tail -n +{seen + 1} {workdir}/log 2>/dev/null",
                                 sudo=True, check=False, quiet=True).splitlines()
            except (OSError, EOFError, paramiko.SSHException, CommandFailed):
                if conn is not None:
                    conn.close()
                    conn = None
                if not lost:
                    ctx.warning("Connection to the device lost; waiting for it to come back.")
                    lost = True
                ctx._check_cancelled()
                if datetime.utcnow() - ctx._start_time > ctx._timeout:
                    raise TimeoutError(f"Task timed out after {ctx._timeout}") from None
                time.sleep(5)
                continue
            for line in lines:
                ctx.log(line)
            seen += len(lines)
            if exit_code:
                conn.run(f"rm -rf {workdir}", sudo=True, check=False, quiet=True)
                return int(exit_code)
            ctx._check_cancelled()
            time.sleep(2)
    finally:
        if conn is not None:
            conn.close()


def _wait_for_reboot(device_id, ctx, down_within=180, up_within=900):
    address = _device(device_id).address
    deadline = time.monotonic() + down_within
    while ssh.port_open(address) and time.monotonic() < deadline:
        time.sleep(3)
    if ssh.port_open(address):
        ctx.error(f"The device still answers {down_within} s after the reboot command.")
    ctx.log("The device went down; waiting for it to come back.")
    deadline = time.monotonic() + up_within
    while time.monotonic() < deadline:
        if ssh.port_open(address):
            ctx.log("The device answers again.")
            time.sleep(10)  # the services behind sshd need a moment
            return
        ctx._check_cancelled()
        time.sleep(5)
    ctx.error(f"The device did not come back within {up_within // 60} minutes.")


def _reboot(device_id, ctx):
    with _connect(device_id, ctx) as conn:
        ctx.log("Rebooting.")
        conn.run("(sleep 2; systemctl reboot) > /dev/null 2>&1 &", sudo=True, quiet=True)
    _wait_for_reboot(device_id, ctx)


# ------------------------------------------------------------------ status

STATUS_SCRIPT = r"""
section() { printf '\n##%s\n' "$1"; }
section hostname; hostname
section meta; cat /opt/ncubed/meta.yaml 2>/dev/null
section system; cat /opt/ncubed/config/local/system.yaml 2>/dev/null
section status; cat /opt/ncubed/status.json 2>/dev/null
section os; (. /etc/os-release; echo "$VERSION_ID")
section serial; dmidecode -s system-serial-number 2>/dev/null
section platform; dmidecode -s system-family 2>/dev/null
section bios; cat /sys/class/dmi/id/bios_version 2>/dev/null
section updates; apt list --upgradable 2>/dev/null | grep -c upgradable
section reboot; [ -f /var/run/reboot-required ] && echo yes || echo no
section tunnel; ip -br addr | grep wg_ | grep -o -e 'WAN[0-9]*' | head -1
section wan
for ns in $(ip netns list 2>/dev/null | cut -d' ' -f1 | grep -o 'ns_WAN[0-9]*' | sort -u); do
  echo "$ns $(ip -n "$ns" -br link 2>/dev/null | grep -v '^lo' | grep -c -w UP)"; done
section services; for s in __SERVICES__; do echo "$s $(systemctl is-active "$s" 2>/dev/null)"; done
section vms; virsh list --all 2>/dev/null | awk 'NR>2 && $2 {print $2, $3, $4}'
""".replace("__SERVICES__", " ".join(SERVICES))


def parse_status(output):
    """The device columns from STATUS_SCRIPT's output."""
    sections, name = {}, None
    for line in output.splitlines():
        if line.startswith("##"):
            name = line[2:].strip()
            sections[name] = []
        elif name:
            sections[name].append(line)
    text = {k: "\n".join(v).strip() for k, v in sections.items()}

    def loaded(key, loader):
        try:
            return loader(text.get(key) or "") or {}
        except (yaml.YAMLError, ValueError):
            return {}

    meta, system = loaded("meta", yaml.safe_load), loaded("system", yaml.safe_load)
    status = loaded("status", json.loads)
    cluster = system.get("cluster") if isinstance(system, dict) else None
    cluster = cluster if isinstance(cluster, dict) else {}
    active = [str(n) for n in (status.get("active_namespaces") or [])]
    wan = {}
    for line in (text.get("wan") or "").splitlines():
        ns, _, links_up = line.partition(" ")
        label = ns.replace("ns_", "")
        if any(label in a for a in active):
            wan[label] = "up"
        else:
            wan[label] = "down" if links_up.strip() not in ("", "0") else "nolink"
    services = {}
    for line in (text.get("services") or "").splitlines():
        unit, _, state = line.partition(" ")
        services[unit] = state.strip() or "unknown"
    for line in (text.get("vms") or "").splitlines():
        vm, _, state = line.partition(" ")
        services[f"VM {vm}"] = state.strip()
    updates = text.get("updates") or ""
    return {
        "hostname": text.get("hostname") or None,
        "serial": text.get("serial") or None,
        "platform": text.get("platform") or None,
        "bios": text.get("bios") or None,
        "ubuntu": text.get("os") or None,
        "ncubed_version": str(meta["version"]) if meta.get("version") else None,
        "cluster_name": cluster.get("name"),
        "cluster_member": cluster.get("member"),
        "cluster_size": cluster.get("size"),
        "orch_status": status.get("orch_status"),
        "wan": wan,
        "tunnel_wan": text.get("tunnel") or None,
        "pending_updates": int(updates) if updates.isdigit() else None,
        "reboot_required": text.get("reboot") == "yes",
        "services": services,
    }


def _read_status(device_id, ctx=None):
    """Read the facts and store them; the failure is stored too, so the page can say
    why a device's figures are old."""
    device = _device(device_id)
    try:
        with _connect(device_id, ctx) as conn:
            facts = parse_status(conn.run(STATUS_SCRIPT, sudo=True, quiet=True, check=False))
    except Exception as e:
        device = _device(device_id)
        device.facts_error = str(e)[:500]
        db.session.commit()
        raise
    device = _device(device_id)
    for key, value in facts.items():
        setattr(device, key, value)
    device.facts_at = device.last_seen = datetime.utcnow()
    device.facts_error = None
    db.session.commit()
    return facts


@job("collect_status")
def collect_status(device_id, ctx=None):
    facts = _read_status(device_id, ctx)
    ctx.log(f"{facts['hostname']}: ncubed {facts['ncubed_version']}, Ubuntu {facts['ubuntu']}, "
            f"{facts['pending_updates']} pending updates, orchestration {facts['orch_status']}")


def collect_all(app, only_unread=False):
    """The scheduled check (beat): every reachable device, without a Task each. A
    device with an unfinished task is left alone. ``only_unread``: just the devices
    never read so far, so a new device shows its figures within a minute."""
    from concurrent.futures import ThreadPoolExecutor

    from .helpers.task_runner import UNFINISHED

    with app.app_context():
        busy = {row[0] for row in db.session.query(Task.device_id)
                .filter(Task.status.in_(UNFINISHED), Task.device_id.isnot(None))}
        ids = [d.id for d in db.session.query(Device).filter(Device.removed_at.is_(None))
               if d.reachable and d.id not in busy
               and not (only_unread and (d.facts_at or d.facts_error))]
        has_login = bool(setting.get(setting.SSH_USER) and setting.get(setting.SSH_PASSWORD))
    if not ids or not has_login:
        return 0

    def one(device_id):
        with app.app_context():
            try:
                _read_status(device_id)
                return True
            except Exception as e:
                logger.warning("Status check of device %s failed: %s", device_id, e)
                return False
            finally:
                db.session.remove()

    with ThreadPoolExecutor(max_workers=16) as pool:
        return sum(pool.map(one, ids))


# ------------------------------------------------------------------ actions

@job("update_ncubed")
def update_ncubed(device_id, version, ctx=None):
    from .actions import upgradeable

    source = Path(current_app.config["UPDATES_DIR"]) / version
    meta_file = source / "ncubed" / "meta.yaml"
    if not meta_file.is_file():
        ctx.error(f"Update {version} is not on this server ({source}).")
    target = yaml.safe_load(meta_file.read_text()) or {}
    before = _read_status(device_id, ctx)["ncubed_version"]
    ctx.log(f"The device runs {before}; installing {version}.")
    if before == version:
        ctx.log("Already on this version: nothing to do.")
        return
    if before and not upgradeable(before, target):
        ctx.error(f"{before} can't go to {version} directly: install "
                  f"{target.get('lowest_previous_version')} first.")
    # On the device the package goes where playbooks/nc-copy_updates.yaml put it, and
    # stays there: /opt/ncubed/updates/<version>. Other versions are left alone.
    updates = "/opt/ncubed/updates"
    package = f"{updates}/{shlex.quote(version)}"
    with _connect(device_id, ctx) as conn:
        # The folder belongs to the login account so it can copy into it (as the
        # playbook arranged); an earlier copy of this version is replaced.
        conn.run(f"mkdir -p {updates} && chown {shlex.quote(conn.user)}: {updates} "
                 f"&& rm -rf {package}", sudo=True, ctx=ctx)
        ctx.log(f"Copying {version} to {updates} on the device.")
        conn.put(str(source), updates, recursive=True)
    code = run_detached(device_id, f"bash {package}/install.sh", ctx)
    if code != 0:
        ctx.error(f"install.sh ended with exit code {code}.")
    after = _read_status(device_id, ctx)["ncubed_version"]
    if after != version:
        ctx.error(f"install.sh finished but the device reports {after}, not {version}.")
    ctx.log(f"The device now runs {after}.")


APT = "DEBIAN_FRONTEND=noninteractive apt-get"
# The lock file is what scripts/upgrade-hosts-and-reboot.py leaves while apt runs: it
# is only removed when every step succeeded, and nothing reboots while it is there.
UPGRADE = (f"touch /opt/ncubed/apt_lock && {APT} -y update && {APT} -yq upgrade "
           f"&& {APT} -y autoremove && rm /opt/ncubed/apt_lock")


@job("upgrade_packages")
def upgrade_packages(device_id, reboot=False, ctx=None):
    code = run_detached(device_id, UPGRADE, ctx, netns=True)
    if code != 0:
        ctx.error(f"apt ended with exit code {code}; /opt/ncubed/apt_lock is left in "
                  "place and the device was not rebooted.")
    if reboot:
        _reboot(device_id, ctx)
    facts = _read_status(device_id, ctx)
    ctx.log(f"{facts['pending_updates']} updates pending"
            + (", a reboot is still required." if facts["reboot_required"] else "."))


@job("reboot")
def reboot(device_id, ctx=None):
    _reboot(device_id, ctx)
    facts = _read_status(device_id, ctx)
    ctx.log(f"Back: orchestration {facts['orch_status']}.")


@job("refresh_host_key")
def refresh_host_key(device_id, ctx=None):
    device = _device(device_id)
    old = ssh.line_fingerprint(device.ssh_host_key)
    device.ssh_host_key = None
    db.session.commit()
    with _connect(device_id, ctx):
        pass
    new = ssh.line_fingerprint(_fresh_key(device_id))
    ctx.log(f"Pinned {new}" + (f" (was {old})." if old and old != new else "."))
    log_audit("device.host_key", object_type="device", object_id=device_id,
              object_label=device.address, changes={"from": old, "to": new}, commit=True)


def _fresh_key(device_id):
    db.session.expire_all()
    return _device(device_id).ssh_host_key


# ------------------------------------------------------------------ starting

def start_job(name, *, device_id=None, rollout_id=None, triggered_by="unknown", **params):
    """Record a Task and run job ``name`` for it; returns the Task.

    ``params`` must be JSON-safe and must not hold secrets (see the module doc).
    """
    from .helpers.task_runner import enqueue

    if name not in JOBS:
        raise KeyError(f"No job named {name!r}")
    task = Task(task_name=name, device_id=device_id, rollout_id=rollout_id,
                status=TaskStatus.PENDING, triggered_by=triggered_by)
    db.session.add(task)
    db.session.commit()
    device = db.session.get(Device, device_id) if device_id else None
    log_audit("task.start", object_type="device" if device_id else None,
              object_id=device_id, object_label=device.name if device else None,
              changes={"job": name, "task_id": task.id, "rollout_id": rollout_id,
                       "params": params},
              actor=triggered_by, commit=True)
    enqueue(task.id, name, {"device_id": device_id, **params})
    return task
