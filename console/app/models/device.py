"""A VEP as this orchestration server knows it.

Which devices exist comes from the inventory the attestation-sync service writes
(app/fleet.py); the console never adds or removes one by hand. Everything under
"as last read" is what the status check found on the device (app/jobs.py,
collect_status) and can be hours old: ``facts_at`` says how old.
"""
from datetime import datetime, timedelta

from flask_appbuilder import Model
from sqlalchemy import JSON, Boolean, Column, DateTime, Integer, String, Text

# Reachable: answered on its SSH port over the tunnel within this long.
SEEN_WITHIN = timedelta(minutes=5)


class Device(Model):
    id = Column(Integer, primary_key=True)
    # The address in the inventory: the device's IPv6 address on the tunnel.
    address = Column(String(255), unique=True, nullable=False)
    wg_public_key = Column(String(64))
    # Gone from the inventory (approval withdrawn): kept for its task history.
    removed_at = Column(DateTime)
    # Pinned on first connect (helpers/ssh.py); a changed key refuses the connection.
    ssh_host_key = Column(Text)
    last_seen = Column(DateTime)

    # --- as last read from the device ---
    facts_at = Column(DateTime)
    facts_error = Column(Text)
    hostname = Column(String(255))
    serial = Column(String(64))
    platform = Column(String(64))
    bios = Column(String(64))
    ubuntu = Column(String(32))
    ncubed_version = Column(String(32))
    cluster_name = Column(String(64))
    cluster_member = Column(Integer)
    cluster_size = Column(Integer)
    # FULL / PARTIAL / DISCONNECTED / NO SERVER, from the device's status.json
    orch_status = Column(String(32))
    # {"WAN0": "up" | "down" | "nolink", ...}
    wan = Column(JSON)
    # The WAN namespace the tunnel to this server runs through.
    tunnel_wan = Column(String(16))
    pending_updates = Column(Integer)
    reboot_required = Column(Boolean)
    services = Column(JSON)

    STATUS_FIELDS = frozenset({
        "last_seen", "facts_at", "facts_error", "hostname", "serial", "platform", "bios",
        "ubuntu", "ncubed_version", "cluster_name", "cluster_member", "cluster_size",
        "orch_status", "wan", "tunnel_wan", "pending_updates", "reboot_required", "services",
    })

    def __repr__(self):
        return self.name

    @property
    def name(self):
        return self.hostname or self.address

    @property
    def reachable(self):
        return bool(self.last_seen and datetime.utcnow() - self.last_seen < SEEN_WITHIN)

    @property
    def clustered(self):
        return bool(self.cluster_size and self.cluster_size > 1)

    @property
    def cluster_role(self):
        if not self.clustered:
            return "standalone"
        return "primary" if self.cluster_member == 1 else "secondary"

    def record_host_key(self, line):
        """Pin the key seen on first connect. On its own connection: the task that
        triggered it may roll its session back."""
        from .. import db

        with db.engine.begin() as conn:
            conn.execute(Device.__table__.update().where(Device.id == self.id)
                         .where(Device.ssh_host_key.is_(None)).values(ssh_host_key=line))
