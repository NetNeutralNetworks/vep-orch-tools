"""The audit trail: who changed what, when (table audit_event, Configuration -> Audit log).

Two ways in:

* **Every change to an audited model is recorded automatically** (``_record_flush``):
  devices, the device login, users and their roles. That covers the
  forms, the CLI and the jobs alike. A row is written in the same transaction as
  the change, so a change and its audit row are committed, or rolled back,
  together. **Credentials never appear**, only "(changed)".
* **Events that change no row** go through ``log_audit``: logins, starting,
  stopping and answering a task, revealing service credentials.

Who: the logged-in user; in a job "<user> (task N)"; on the CLI "cli (<os user>)";
otherwise "system". Every committed event is also written as a JSON line to the
"vep_console.audit" logger (the container log) and, with VEP_CONSOLE_AUDIT_SYSLOG
set ("host" or "host:port", UDP), to syslog for a SIEM.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import logging.handlers
import os
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum

from flask import g, has_request_context, request
from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from .models.audit import AuditEvent

logger = logging.getLogger("vep_console.audit")

MASK = "(changed)"
_actor: contextvars.ContextVar[str | None] = contextvars.ContextVar("audit_actor", default=None)


# ------------------------------------------------------------------ who

def set_actor(actor: str | None) -> None:
    """Credit everything this context does to ``actor`` (the CLI, a job)."""
    _actor.set(actor)


def cli_actor() -> str:
    """The person behind a CLI command: who ran make on the host (make passes
    VEP_CONSOLE_CLI_USER; the container's own user is always the app user), else
    the process's user or uid."""
    user = os.environ.get("VEP_CONSOLE_CLI_USER")
    if not user:
        try:
            import getpass

            user = getpass.getuser()
        except (KeyError, OSError):  # a uid without a passwd entry (dev: runs as you)
            user = f"uid {os.getuid()}"
    return f"cli ({user})"


@contextlib.contextmanager
def acting_as(actor: str):
    token = _actor.set(actor)
    try:
        yield
    finally:
        _actor.reset(token)


def current_actor() -> str:
    explicit = _actor.get()
    if explicit:
        return explicit
    if has_request_context():
        user = getattr(g, "user", None)
        if user is None:
            from flask_login import current_user

            user = current_user
        if user is not None and getattr(user, "is_authenticated", False):
            return user.username
        return "anonymous"
    return "system"


def _source() -> str | None:
    if not has_request_context():
        return None
    route = request.access_route  # X-Forwarded-For from Traefik, else the peer
    return (route[0] if route else request.remote_addr or "")[:64] or None


# ------------------------------------------------------------------ what

@dataclass(frozen=True)
class Audited:
    name: str
    label: str  # attribute shown to people
    secrets: frozenset = frozenset()
    ignore: frozenset = frozenset()
    collections: tuple = ()  # relationships recorded as added/removed names
    secret_if: object = None  # obj -> bool: then all its columns but the label are secret


_REGISTRY: dict[type, Audited] | None = None


def _registry() -> dict[type, Audited]:
    """Built on first use: the models import the app, the app imports this module."""
    global _REGISTRY
    if _REGISTRY is None:
        from . import appbuilder
        from .models.device import Device
        from .models.setting import Setting

        sm = appbuilder.sm
        _REGISTRY = {
            # The status check rewrites the facts all day: only what people or the
            # inventory change is recorded.
            Device: Audited("device", "address", ignore=Device.STATUS_FIELDS),
            Setting: Audited("setting", "key", secrets=frozenset({"value"})),
            sm.user_model: Audited(
                "user", "username", secrets=frozenset({"password"}),
                # Bookkeeping FAB updates on every login.
                ignore=frozenset({"last_login", "login_count", "fail_login_count",
                                  "changed_on", "created_on", "changed_by_fk",
                                  "created_by_fk"}),
                collections=("roles",),
            ),
            # Not its permissions: FAB re-syncs those at start-up, which would
            # flood the trail. Who holds a role is recorded on the user.
            sm.role_model: Audited("role", "name"),
        }
    return _REGISTRY


def _spec(obj) -> Audited | None:
    registry = _registry()
    for cls in type(obj).__mro__:
        if cls in registry:
            return registry[cls]
    return None


def _json(value):
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.name
    return str(value)


def _diff(obj, spec: Audited, kind: str) -> dict:
    state = sa_inspect(obj)
    changes = {}
    secret_row = spec.secret_if is not None and spec.secret_if(obj)
    for attr in state.mapper.column_attrs:
        key = attr.key
        if key in spec.ignore:
            continue
        if kind == "update":
            history = state.attrs[key].history
            if not history.has_changes():
                continue
            old = history.deleted[0] if history.deleted else None
            new = history.added[0] if history.added else None
            # FAB's forms turn an empty field into "": nothing changed for a person.
            if old == new or (old in (None, "") and new in (None, "")):
                continue
        elif kind == "create":
            old, new = None, state.dict.get(key)
            if new is None:
                continue
        else:  # delete: what was loaded (FAB loads the row before deleting it)
            old, new = state.dict.get(key), None
            if old is None:
                continue
        if key in spec.secrets or (secret_row and key not in (spec.label, "id")):
            changes[key] = {"from": MASK if old else None, "to": MASK if new else None}
        else:
            changes[key] = {"from": _json(old), "to": _json(new)}
    for name in spec.collections:
        history = state.attrs[name].history
        # None, not (), for a collection a new object never loaded.
        added = [str(x) for x in history.added or ()]
        removed = [str(x) for x in history.deleted or ()]
        if kind == "create":
            added = [str(x) for x in state.dict.get(name) or []]
        if added or removed:
            changes[name] = {"added": added, "removed": removed}
    return changes


def _label(obj, spec: Audited) -> str | None:
    value = sa_inspect(obj).dict.get(spec.label)
    return None if value is None else str(value)[:255]


def _row(action, *, object_type=None, object_id=None, object_label=None, changes=None,
         note=None, actor=None) -> dict:
    return {
        "actor": (actor or current_actor())[:255],
        "action": action[:64],
        "object_type": object_type,
        "object_id": None if object_id is None else str(object_id)[:64],
        "object_label": None if object_label is None else str(object_label)[:255],
        "changes": changes,
        "source": _source(),
        "note": note,
    }


def _record_flush(session, flush_context):
    """after_flush: new rows have their ids, history still shows the old values."""
    rows = []
    for kind, objects in (("create", session.new), ("update", session.dirty),
                          ("delete", session.deleted)):
        for obj in objects:
            spec = _spec(obj)
            if spec is None:
                continue
            changes = _diff(obj, spec, kind)
            if not changes:
                continue
            # The primary key, not state.identity: a new row has its id by now,
            # but identity is only set after the flush.
            pk = sa_inspect(obj).mapper.primary_key_from_instance(obj)
            rows.append(_row(
                f"{spec.name}.{kind}", object_type=spec.name,
                object_id=pk[0] if pk else None,
                object_label=_label(obj, spec), changes=changes,
            ))
    if rows:
        # Core insert on the flush's own connection: same transaction, no re-flush.
        session.connection().execute(AuditEvent.__table__.insert(), rows)
        session.info.setdefault("audit_pending", []).extend(rows)


def _mirror_committed(session):
    for row in session.info.pop("audit_pending", []):
        _emit(row)


def _forget_rolled_back(session, *_):
    session.info.pop("audit_pending", None)


def _emit(row):
    logger.info(json.dumps(row, default=str, sort_keys=True))


# ------------------------------------------------------------------ explicit events

def log_audit(action, *, object_type=None, object_id=None, object_label=None, changes=None,
              note=None, actor=None, commit=False):
    """Record an event that changes no audited row. With ``commit`` it is committed
    now (with whatever else the session holds); otherwise with the caller's commit."""
    from . import db

    row = _row(action, object_type=object_type, object_id=object_id,
               object_label=object_label, changes=changes, note=note, actor=actor)
    db.session.execute(AuditEvent.__table__.insert().values(**row))
    db.session.info.setdefault("audit_pending", []).append(row)
    if commit:
        db.session.commit()
    return row


def record_on(conn, action, **fields):
    """Record on a Core connection the caller commits (code that bypasses the ORM
    session on purpose, e.g. Device.record_host_key). Returns the row; pass it to
    ``emit`` after the commit."""
    row = _row(action, **fields)
    conn.execute(AuditEvent.__table__.insert(), [row])
    return row


emit = _emit


# ------------------------------------------------------------------ setup

def _keep_old_value(target, value, oldvalue, initiator):
    return value


def _track_old_values():
    """Load the stored value before an audited column is overwritten. By default
    SQLAlchemy doesn't for an expired attribute (after a commit), and the trail
    would show "from: null" for a value that was set."""
    for cls, spec in _registry().items():
        for attr in sa_inspect(cls).column_attrs:
            if attr.key in spec.ignore:
                continue
            attribute = getattr(cls, attr.key)
            if not event.contains(attribute, "set", _keep_old_value):
                event.listen(attribute, "set", _keep_old_value, active_history=True,
                             retval=True)


def install_audit(app, appbuilder):
    """Hook the trail into SQLAlchemy and the login flow; once, at start-up."""
    _track_old_values()
    if not event.contains(Session, "after_flush", _record_flush):
        event.listen(Session, "after_flush", _record_flush)
        event.listen(Session, "after_commit", _mirror_committed)
        event.listen(Session, "after_rollback", _forget_rolled_back)
        event.listen(Session, "after_soft_rollback", _forget_rolled_back)
    _install_syslog(os.environ.get("VEP_CONSOLE_AUDIT_SYSLOG"))
    _install_login_events(appbuilder)


def _install_syslog(target):
    for handler in [h for h in logger.handlers if getattr(h, "_nc_audit_syslog", False)]:
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.INFO)
    if not target:
        return
    host, _, port = target.partition(":")
    try:
        handler = logging.handlers.SysLogHandler(
            address=(host, int(port or 514)), facility=logging.handlers.SysLogHandler.LOG_LOCAL4
        )
    except (OSError, ValueError) as e:
        # A typo in the setting must not stop the app; the trail is still in the DB.
        logging.getLogger(__name__).warning(
            "VEP_CONSOLE_AUDIT_SYSLOG=%s unusable (%s): audit events go to the database "
            "and the container log only", target, e)
        return
    handler.setFormatter(logging.Formatter("vep-console-audit %(message)s"))
    handler._nc_audit_syslog = True
    logger.addHandler(handler)


_login_events_installed = False


def _install_login_events(appbuilder):
    global _login_events_installed
    from flask_login import user_logged_in, user_logged_out

    if _login_events_installed:
        return
    _login_events_installed = True

    def logged_in(sender, user, **_):
        log_audit("login", object_type="user", object_id=user.id, object_label=user.username,
                  actor=user.username, commit=True)

    def logged_out(sender, user, **_):
        if user is not None and getattr(user, "is_authenticated", False):
            log_audit("logout", object_type="user", object_id=user.id,
                      object_label=user.username, actor=user.username, commit=True)

    user_logged_in.connect(logged_in, weak=False)
    user_logged_out.connect(logged_out, weak=False)

    # Failed logins: FAB returns None from its auth methods. Wrapped on the
    # security manager instance, which is what FAB's login views call.
    sm = appbuilder.sm

    def failing(method_name, who):
        original = getattr(sm, method_name)

        def wrapper(*args, **kwargs):
            user = original(*args, **kwargs)
            if user is None:
                log_audit("login.failed", object_type="user", object_label=who(args, kwargs),
                          actor="anonymous", commit=True)
            return user

        setattr(sm, method_name, wrapper)

    failing("auth_user_db", lambda args, kwargs: (args or [kwargs.get("username")])[0])
    failing("auth_user_oauth",
            lambda args, kwargs: ((args or [kwargs.get("userinfo")])[0] or {}).get("username"))
