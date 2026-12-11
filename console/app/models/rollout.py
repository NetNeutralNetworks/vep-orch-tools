"""A rollout: one action on several devices, in batches (app/rollouts.py).

Each device in it gets its own Task when its batch starts, so the log, the status
and Stop are per device. A device that the pre-check rules out is kept as skipped,
with the reason.
"""
import enum

from flask_appbuilder import Model
from sqlalchemy import JSON, Boolean, Column, DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func


class RolloutStatus(enum.Enum):
    RUNNING = "running"
    SUCCESS = "success"
    # A batch had a failure, so the next batches were not started.
    HALTED = "halted"
    STOPPED = "stopped"


class Rollout(Model):
    id = Column(Integer, primary_key=True)
    action = Column(String(64), nullable=False)
    params = Column(JSON)
    status = Column(Enum(RolloutStatus), default=RolloutStatus.RUNNING, nullable=False)
    created_at = Column(DateTime, server_default=func.now())
    finished_at = Column(DateTime)
    created_by = Column(String(255))
    # The batch that runs now (1-based).
    batch = Column(Integer, nullable=False, default=1)
    stop_on_failure = Column(Boolean, nullable=False, default=True)
    hosts = relationship("RolloutHost", back_populates="rollout",
                         order_by="RolloutHost.position")

    def __repr__(self):
        return f"rollout #{self.id} {self.action}"


class RolloutHost(Model):
    __tablename__ = "rollout_host"
    id = Column(Integer, primary_key=True)
    rollout_id = Column(Integer, ForeignKey("rollout.id"), nullable=False, index=True)
    device_id = Column(Integer, ForeignKey("device.id"), nullable=False)
    position = Column(Integer, nullable=False)
    # 0: skipped by the pre-check.
    batch = Column(Integer, nullable=False)
    skip_reason = Column(Text)
    task_id = Column(Integer, ForeignKey("task.id"))
    rollout = relationship("Rollout", back_populates="hosts")
    device = relationship("Device")
    task = relationship("Task")
