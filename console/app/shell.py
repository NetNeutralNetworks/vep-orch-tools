"""A live shell on a device, from its page, over Socket.IO. After nc-inflator's vtysh
shell (app/vty.py there), with one difference: the web process has no route to the
devices and never reads the device login, so it does not hold the SSH session. A
separate worker does (compose service "shell", on the host's network):

    browser  <- Socket.IO ->  web  <- Redis ->  shell worker  <- SSH ->  device

The browser opens it with ``shell_open``, types with ``shell_input`` and resizes with
``shell_resize``; the web puts those on a Redis list per session. The worker
(``run_session``) reads the list, writes to the SSH channel and emits the device's
output as ``shell_output`` to that one browser connection.

Only for users with FleetView's ``can_shell`` (Operator and Admin; config.py).
The account is the device login, which may sudo: a shell is as powerful as it gets,
so opening and closing one are in the audit log, with who and for how long. What
is typed is not recorded. A session closes after ``IDLE_SECONDS`` without input,
after ``MAX_SECONDS``, or when the browser goes away.
"""
from __future__ import annotations

import codecs
import json
import logging
import secrets
import threading
import time

logger = logging.getLogger(__name__)

IDLE_SECONDS = 15 * 60
MAX_SECONDS = 2 * 60 * 60
QUEUE = "shell"
TASK = "vep_console.shell"
# Input waits here for the worker; gone by itself when a session is abandoned.
_KEY_TTL = MAX_SECONDS + 600
_MAX_INPUT = 64 * 1024

_redis_client = None
_emitter = None
_lock = threading.Lock()
# Web process only (gunicorn runs one worker; its threads share this):
# Socket.IO connection id -> session id.
_sessions: dict[str, str] = {}


def _key(session_id):
    return f"vep_console:shell:{session_id}:in"


def _redis():
    global _redis_client
    with _lock:
        if _redis_client is None:
            import redis

            from . import app

            _redis_client = redis.Redis.from_url(app.config["REDIS_URL"])
        return _redis_client


def _push(session_id, message):
    client = _redis()
    client.rpush(_key(session_id), json.dumps(message))
    client.expire(_key(session_id), _KEY_TTL)


def _size(data):
    """(cols, rows) from a browser message, within what a terminal can be."""
    def clamp(value, default, low, high):
        try:
            return max(low, min(high, int(value)))
        except (TypeError, ValueError):
            return default

    data = data or {}
    return clamp(data.get("cols"), 120, 20, 500), clamp(data.get("rows"), 32, 5, 200)


# ------------------------------------------------------------------ web side

def _allowed() -> bool:
    from flask_login import current_user

    if not current_user.is_authenticated:
        return False
    from . import appbuilder

    return appbuilder.sm._has_view_access(current_user, "can_shell", "FleetView")


def end(sid):
    """Tell the worker to hang up the session of this browser connection, if any."""
    session_id = _sessions.pop(sid, None)
    if session_id:
        try:
            _push(session_id, {"t": "close"})
            # Nobody reads it if the session already ended by itself.
            _redis().expire(_key(session_id), 120)
        except Exception:
            logger.warning("Could not signal the end of shell session %s", session_id,
                           exc_info=True)


def register_shell(socketio, db):
    from flask import current_app, request
    from flask_login import current_user
    from flask_socketio import emit

    @socketio.on("shell_open")
    def shell_open(data):
        from .audit import log_audit
        from .models.device import Device

        sid = request.sid
        if not _allowed():
            emit("shell_closed", {"reason": "You may not open a shell."})
            return
        if not current_app.config.get("REDIS_URL"):
            emit("shell_closed", {"reason": "Shells need Redis and the shell worker."})
            return
        try:
            device = db.session.get(Device, int((data or {}).get("device_id")))
        except (TypeError, ValueError):
            device = None
        if device is None or device.removed_at:
            emit("shell_closed", {"reason": "No such device."})
            return
        end(sid)
        cols, rows = _size(data)
        session_id = secrets.token_urlsafe(16)
        _sessions[sid] = session_id
        log_audit("device.shell", object_type="device", object_id=device.id,
                  object_label=device.name, note=f"session {session_id[:8]}", commit=True)
        from .worker import celery

        celery.send_task(TASK, queue=QUEUE, expires=30, args=[
            session_id, sid, device.id, cols, rows, current_user.username])

    @socketio.on("shell_input")
    def shell_input(data):
        session_id = _sessions.get(request.sid)
        text = (data or {}).get("data")
        if session_id and isinstance(text, str) and 0 < len(text) <= _MAX_INPUT:
            _push(session_id, {"t": "in", "d": text})

    @socketio.on("shell_resize")
    def shell_resize(data):
        session_id = _sessions.get(request.sid)
        if session_id:
            cols, rows = _size(data)
            _push(session_id, {"t": "size", "c": cols, "r": rows})

    @socketio.on("shell_close")
    def shell_close(_data=None):
        end(request.sid)


# ------------------------------------------------------------------ worker side

def _emit(event, payload, sid):
    """To one browser connection, through Socket.IO's Redis message queue."""
    global _emitter
    with _lock:
        if _emitter is None:
            from flask_socketio import SocketIO

            from . import app

            _emitter = SocketIO(message_queue=app.config["REDIS_URL"])
    _emitter.emit(event, payload, to=sid)


def run_session(app, db, session_id, sid, device_id, cols, rows, username):
    """Hold one shell: connect, relay both ways until it ends, say why it ended."""
    from . import jobs
    from .audit import log_audit
    from .models.device import Device

    started = time.monotonic()
    client = _redis()
    key = _key(session_id)
    conn = channel = None
    name = f"device {device_id}"
    reason = "The shell ended."
    with app.app_context():
        try:
            device = db.session.get(Device, device_id)
            if device is None or device.removed_at:
                raise ValueError("No such device.")
            name = device.name
            conn = jobs._connect(device_id)
            db.session.commit()  # a host key pinned on first connect
            transport = conn.ssh.get_transport()
            transport.set_keepalive(30)
            channel = transport.open_session()
            channel.get_pty(term="xterm-256color", width=cols, height=rows)
            channel.invoke_shell()
        except Exception as e:
            db.session.rollback()
            logger.warning("Shell on %s for %s could not open: %s", name, username, e)
            _emit("shell_closed", {"reason": f"Could not connect to {name}: {e}"}, sid)
            if conn:
                conn.close()
            client.delete(key)
            db.session.remove()
            return
        db.session.remove()  # no database connection held while the shell is open

        _emit("shell_opened", {"device": name, "idle_minutes": IDLE_SECONDS // 60}, sid)
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        last_input = started
        try:
            while True:
                now = time.monotonic()
                if now - last_input > IDLE_SECONDS:
                    reason = f"Closed after {IDLE_SECONDS // 60} minutes without input."
                    break
                if now - started > MAX_SECONDS:
                    reason = f"Closed after {MAX_SECONDS // 3600} hours; open it again."
                    break
                busy = False
                if channel.recv_ready():
                    text = decoder.decode(channel.recv(8192))
                    if text:
                        _emit("shell_output", {"data": text}, sid)
                    busy = True
                elif channel.exit_status_ready() or channel.closed:
                    break
                raw = client.lpop(key)
                if raw is not None:
                    busy = True
                    message = json.loads(raw)
                    if message["t"] == "in":
                        last_input = now
                        channel.sendall(message["d"].encode())
                    elif message["t"] == "size":
                        channel.resize_pty(width=message["c"], height=message["r"])
                    elif message["t"] == "close":
                        reason = "Closed."
                        break
                if not busy:
                    time.sleep(0.03)
        except Exception as e:
            logger.warning("Shell on %s for %s failed: %s", name, username, e)
            reason = f"Connection lost: {e}"
        finally:
            for thing in (channel, conn):
                try:
                    thing.close()
                except Exception:  # noqa: S110 (closing a connection that may be gone)
                    pass
            client.delete(key)
        _emit("shell_closed", {"reason": reason}, sid)
        try:
            minutes = (time.monotonic() - started) / 60
            log_audit("device.shell_closed", object_type="device", object_id=device_id,
                      object_label=name, actor=username, commit=True,
                      note=f"session {session_id[:8]}, {minutes:.1f} min: {reason}")
        except Exception:
            db.session.rollback()
            logger.warning("Could not record the end of shell session %s", session_id,
                           exc_info=True)
        finally:
            db.session.remove()
