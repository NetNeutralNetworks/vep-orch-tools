"""Which VEPs exist and whether they answer.

* ``sync_inventory``: the devices are the hosts in the Ansible inventory that the
  attestation-sync service of this repo keeps (server/services). A host that
  disappears there is marked removed, not deleted: its tasks stay readable.
* ``check_reachable``: a TCP connect to each device's SSH port over the tunnel, no
  login. Cheap enough to run every minute for the whole fleet.
"""
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import yaml

from .helpers import ssh
from .models.device import Device

logger = logging.getLogger(__name__)


def read_inventory(path):
    """{address: metadata} for the hosts under BRANCH; {} when there is no file yet."""
    try:
        with open(path) as f:
            data = yaml.safe_load(f) or {}
    except FileNotFoundError:
        logger.warning("Inventory %s not found: no devices to sync", path)
        return None
    hosts = (((data.get("all") or {}).get("children") or {}).get("BRANCH") or {}).get("hosts")
    return {str(address): (meta or {}) for address, meta in (hosts or {}).items()}


def sync_inventory(app, db):
    """Bring the device table in line with the inventory; (added, removed, restored)."""
    with app.app_context():
        hosts = read_inventory(app.config["INVENTORY_FILE"])
        if hosts is None:
            return 0, 0, 0
        known = {d.address: d for d in db.session.query(Device).all()}
        added = removed = restored = 0
        for address, meta in hosts.items():
            device = known.get(address)
            if device is None:
                db.session.add(Device(address=address, wg_public_key=meta.get("wg_public_key")))
                added += 1
                continue
            if device.removed_at is not None:
                device.removed_at = None
                restored += 1
            key = meta.get("wg_public_key")
            if key and device.wg_public_key != key:
                device.wg_public_key = key
        for address, device in known.items():
            if address not in hosts and device.removed_at is None:
                device.removed_at = datetime.utcnow()
                removed += 1
        db.session.commit()
        return added, removed, restored


def check_reachable(app, db):
    with app.app_context():
        devices = db.session.query(Device).filter(Device.removed_at.is_(None)).all()
        if not devices:
            return 0
        with ThreadPoolExecutor(max_workers=32) as pool:
            answers = list(pool.map(lambda d: ssh.port_open(d.address), devices))
        now = datetime.utcnow()
        up = 0
        for device, answered in zip(devices, answers, strict=True):
            if answered:
                device.last_seen = now
                up += 1
        db.session.commit()
        return up
