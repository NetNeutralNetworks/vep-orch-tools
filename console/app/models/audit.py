"""Who changed what, when: an append-only audit trail (see app/audit.py).

Rows are only ever inserted. Nothing in the app updates or deletes them, and the
Audit log page is read-only.
"""
from flask_appbuilder import Model
from sqlalchemy import JSON, Column, DateTime, Index, Integer, String, Text
from sqlalchemy.sql import func


class AuditEvent(Model):
    __tablename__ = "audit_event"

    id = Column(Integer, primary_key=True)
    ts = Column(DateTime, server_default=func.now(), nullable=False)
    # "alice", "alice (task 12)", "cli (root)", "system"
    actor = Column(String(255), nullable=False)
    # "device.update", "task.start", "login.failed", …
    action = Column(String(64), nullable=False)
    object_type = Column(String(64))
    object_id = Column(String(64))
    # What a person recognises (fqdn, customer id, username), kept after a delete.
    object_label = Column(String(255))
    # {"field": {"from": …, "to": …}} for changes; job parameters for tasks.
    # Credentials only ever appear as "(changed)".
    changes = Column(JSON)
    source = Column(String(64))  # client address as the proxy reports it
    note = Column(Text)

    def __repr__(self):
        return f"{self.action} {self.object_label or ''} by {self.actor}"


Index("ix_audit_event_ts", AuditEvent.ts)
Index("ix_audit_event_object", AuditEvent.object_type, AuditEvent.object_id)
