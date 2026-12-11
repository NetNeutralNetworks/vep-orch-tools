"""A task: one job on one device (or none), with its log. From nc-inflator."""
import enum

from flask_appbuilder import Model
from sqlalchemy import Column, DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func


class TaskStatus(enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_FOR_INPUT = "waiting_for_input"
    SUCCESS = "success"
    ERROR = "error"
    CANCELLED = "cancelled"


class Task(Model):
    id = Column(Integer, primary_key=True)
    task_name = Column(String(255), nullable=False)
    device_id = Column(Integer, ForeignKey("device.id"), nullable=True, index=True)
    # The rollout it is part of (app/rollouts.py), if any.
    rollout_id = Column(Integer, ForeignKey("rollout.id"), nullable=True, index=True)
    status = Column(Enum(TaskStatus), default=TaskStatus.PENDING, nullable=False)
    started_at = Column(DateTime, server_default=func.now())
    finished_at = Column(DateTime, nullable=True)
    triggered_by = Column(String(255), nullable=True)
    # The Celery message it runs as; revoking it kills a stuck task's worker process.
    celery_id = Column(String(64), nullable=True)
    logs = relationship("TaskLog", back_populates="task", order_by="TaskLog.sequence")

    def __repr__(self):
        return f"<Task {self.id} {self.task_name} {self.status.value}>"


class TaskLog(Model):
    __tablename__ = "task_log"
    id = Column(Integer, primary_key=True)
    task_id = Column(Integer, ForeignKey("task.id"), nullable=False, index=True)
    sequence = Column(Integer, nullable=False)
    message = Column(Text, nullable=False)
    level = Column(String(16), nullable=False, default="info", server_default="info")
    timestamp = Column(DateTime, server_default=func.now())
    task = relationship("Task", back_populates="logs")
