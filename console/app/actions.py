"""What an operator can run on a VEP: the catalog behind Fleet -> Run action.

Each action names its job (app/jobs.py), says in plain words what it does to the
device, and has a pre-check: a reason not to run it on a given device, from what
the console already knows. The job checks again on the device itself.
"""
from dataclasses import dataclass
from pathlib import Path

import yaml
from flask import current_app

HIGH, MEDIUM, LOW = "high", "medium", "low"
RISK_LABEL = {HIGH: "Interrupts service", MEDIUM: "May restart services", LOW: "No impact"}


@dataclass(frozen=True)
class Action:
    id: str
    name: str
    risk: str
    description: str
    effect: str
    replaces: str  # the playbook or script in this repo it takes over from

    @property
    def risk_label(self):
        return RISK_LABEL[self.risk]


ACTIONS = {a.id: a for a in [
    Action("update_ncubed", "Update ncubed software", HIGH,
           "Copies the chosen update to /opt/ncubed/updates on the device and runs its "
           "install.sh.",
           "Restarts the ncubed network services. Expect a short WAN interruption.",
           "playbooks/nc-copy_updates.yaml and nc-update_opt_ncubed.yaml"),
    Action("upgrade_packages", "Upgrade Ubuntu packages", MEDIUM,
           "Runs apt update and upgrades all packages through the active WAN namespace.",
           "Services may restart. With reboot enabled the device is offline for a few "
           "minutes.",
           "scripts/upgrade-hosts-and-reboot.py, playbooks/nc-update_system.yaml"),
    Action("reboot", "Reboot device", HIGH,
           "Restarts the appliance and its virtual machines, then waits for it to answer.",
           "All traffic through the device stops until it is back.",
           "an ad hoc command"),
    Action("collect_status", "Refresh status", LOW,
           "Reads version, cluster role, uplinks, pending updates and services.",
           "No impact on the device.",
           "nothing: new"),
    Action("refresh_host_key", "Refresh SSH host key", LOW,
           "Forgets the pinned SSH host key and pins the one the device shows now.",
           "No impact on the device. Only after a reinstall: a changed key can also "
           "mean someone is impersonating the device.",
           "playbooks/nc-update_known_hosts.yaml"),
]}


def versions():
    """The update packages on this server, newest first:
    [{"version", "lowest_previous_version"}]."""
    found = []
    root = Path(current_app.config["UPDATES_DIR"])
    for meta_file in root.glob("*/ncubed/meta.yaml"):
        try:
            meta = yaml.safe_load(meta_file.read_text()) or {}
        except (OSError, yaml.YAMLError):
            continue
        version = str(meta.get("version") or meta_file.parent.parent.name)
        found.append({"version": version,
                      "lowest_previous_version": meta.get("lowest_previous_version")})
    return sorted(found, key=lambda v: v["version"], reverse=True)


def _as_number(version):
    try:
        return int(str(version).replace("-", ""))
    except (TypeError, ValueError):
        return None


def upgradeable(current, target_meta):
    """The rule of install.sh (n3 test upgradeable): the device must run at least the
    target's lowest_previous_version."""
    lowest = _as_number(target_meta.get("lowest_previous_version"))
    now = _as_number(current)
    return lowest is None or (now is not None and lowest <= now)


def precheck(action_id, device, params):
    """Why this action would not run on this device, or None."""
    if device.removed_at is not None:
        return "No longer in the inventory"
    if not device.reachable:
        return "Unreachable: no answer over the tunnel"
    if action_id == "update_ncubed":
        target = params.get("version")
        meta = next((v for v in versions() if v["version"] == target), None)
        if meta is None:
            return f"Update {target} is not on this server"
        if device.ncubed_version == target:
            return f"Already on {target}"
        if device.ncubed_version and (_as_number(device.ncubed_version) or 0) > (
                _as_number(target) or 0):
            return f"Runs a newer version ({device.ncubed_version})"
        if device.ncubed_version and not upgradeable(device.ncubed_version, meta):
            return f"Needs {meta['lowest_previous_version']} first"
    return None
