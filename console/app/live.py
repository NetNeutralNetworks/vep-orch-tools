"""Read from a device while someone looks at its page: the state of its WAN
namespaces and the latest log lines of a service. Nothing is stored.

Like the shell (app/shell.py) the web cannot reach a device itself: the page asks
over Socket.IO (``device_wan``, ``device_log``), the web hands the question to the
shell worker, and the worker answers that one browser connection
(``device_wan_result``, ``device_log_result``).

For everyone who may see the device page (FleetView ``can_show``): it only reads.
"""
from __future__ import annotations

import ipaddress
import logging
import shlex
import time

from . import shell

logger = logging.getLogger(__name__)

TASK_WAN = "vep_console.device_wan"
TASK_LOG = "vep_console.device_log"
LOG_LINES = 200
MAX_LOG_CHARS = 200_000
# One question of each kind per browser connection every so often: each costs an
# SSH session.
MIN_SECONDS_BETWEEN = 2
_last_asked: dict[tuple[str, str], float] = {}

# Where each service of the ncubed software writes its log (its init.py).
SERVICE_LOGS = {
    "ncubed-network": "/var/log/ncubed.networkd.log",
    "ncubed-callhome": "/var/log/ncubed.callhome.log",
    "ncubed-monitoring": "/var/log/ncubed.monitoring.log",
    "ncubed-watchdog": "/var/log/ncubed.watchdogd.log",
}

# Tunnels are named wg_<orch id>_<namespace> by the callhome service, so the name
# says which uplink a tunnel runs over. "wg show all dump" is avoided: it prints the
# private key. The public address is asked the way the watchdog's debug script does
# (curl ifconfig.me from inside the namespace), for all namespaces at once.
WAN_SCRIPT = r"""
section() { printf '\n##%s\n' "$1"; }
namespaces=$(ip netns list 2>/dev/null | cut -d' ' -f1 | grep -o 'ns_WAN[0-9]*' | sort -u)
tmp=$(mktemp -d)
for ns in $namespaces; do
  (timeout 8 ip netns exec "$ns" curl -s -m 6 ifconfig.me > "$tmp/$ns" 2>/dev/null) &
done
wait
section now; date +%s
section endpoints; wg show all endpoints 2>/dev/null
section handshakes; wg show all latest-handshakes 2>/dev/null
section transfer; wg show all transfer 2>/dev/null
for ns in $namespaces; do
  section "ns $ns"
  ip -n "$ns" -br addr 2>/dev/null | grep -v '^lo ' | sed 's/^/addr /'
  echo "route $(ip -n "$ns" route show default 2>/dev/null | head -1)"
  echo "public $(head -c 100 "$tmp/$ns" 2>/dev/null | head -1)"
done
rm -rf "$tmp"
"""


def _address(text):
    """The text when it is an IP address (ifconfig.me behind a captive portal answers
    with a page), else None."""
    try:
        return str(ipaddress.ip_address(text.strip()))
    except ValueError:
        return None


def parse_wan(output):
    """WAN_SCRIPT's output as ``{"namespaces": [...], "other_tunnels": [...]}``."""
    sections, name = {}, None
    for line in output.splitlines():
        if line.startswith("##"):
            name = line[2:].strip()
            sections[name] = []
        elif name and line.strip():
            sections[name].append(line)

    def table(key):  # "interface  peer  value..." lines of wg show all <field>
        rows = {}
        for line in sections.get(key, []):
            parts = line.split()
            if len(parts) >= 3:
                rows[parts[0]] = parts[2:]
        return rows

    try:
        now = int((sections.get("now") or ["0"])[0])
    except ValueError:
        now = 0
    endpoints, handshakes, transfer = table("endpoints"), table("handshakes"), table("transfer")
    tunnels = []
    for interface in sorted(set(endpoints) | set(handshakes)):
        try:
            last = int(handshakes.get(interface, ["0"])[0])
        except ValueError:
            last = 0
        counters = transfer.get(interface, [])
        endpoint = endpoints.get(interface, [""])[0]
        _, _, rest = interface.partition("_")  # wg_<id>_<namespace>
        orch_id, _, namespace = rest.partition("_")
        tunnels.append({
            "name": interface, "orch_id": orch_id, "namespace": namespace or None,
            "endpoint": None if endpoint in ("", "(none)") else endpoint,
            "handshake_age": (max(0, now - last) if last and now else None),
            "rx": int(counters[0]) if len(counters) > 1 and counters[0].isdigit() else None,
            "tx": int(counters[1]) if len(counters) > 1 and counters[1].isdigit() else None,
        })

    namespaces = []
    for key, lines in sections.items():
        if not key.startswith("ns "):
            continue
        ns = key[3:].strip()
        addresses, gateway, public = [], None, None
        for line in lines:
            kind, _, value = line.partition(" ")
            if kind == "addr":
                parts = value.split()
                if len(parts) >= 3:
                    addresses.append({"interface": parts[0], "state": parts[1],
                                      "addresses": parts[2:]})
            elif kind == "route":
                words = value.split()
                gateway = words[words.index("via") + 1] if "via" in words[:-1] else None
            elif kind == "public":
                public = _address(value)
        namespaces.append({
            "name": ns, "label": ns.replace("ns_", ""), "addresses": addresses,
            "gateway": gateway, "public_ip": public,
            "tunnels": [t for t in tunnels if t["namespace"] == ns],
        })
    known = {n["name"] for n in namespaces}
    return {"namespaces": namespaces,
            "other_tunnels": [t for t in tunnels if t["namespace"] not in known]}


def log_command(service):
    """The last lines of a service's own log file and of its systemd journal."""
    path = shlex.quote(SERVICE_LOGS[service])
    return (f"echo '##file'; tail -n {LOG_LINES} {path} 2>/dev/null; "
            f"echo; echo '##journal'; journalctl -u {shlex.quote(service)} -n 50 --no-pager "
            "-o short-iso 2>/dev/null")


def parse_log(output):
    file_part, _, journal = output.partition("##journal")
    file_part = file_part.replace("##file", "", 1)
    return {"file": file_part.strip("\n")[-MAX_LOG_CHARS:],
            "journal": journal.strip("\n")[-MAX_LOG_CHARS:]}


# ------------------------------------------------------------------ web side

def forget(sid):
    """A browser connection is gone (app/events.py): drop what is kept about it."""
    for key in [k for k in list(_last_asked) if k[0] == sid]:
        _last_asked.pop(key, None)


def register_live(socketio, db):
    from flask import current_app, request
    from flask_socketio import emit

    from .events import _allowed
    from .models.device import Device

    def device_for(data, event):
        """The device asked about, or None after telling the page why not."""
        sid = request.sid
        if not _allowed("can_show", "FleetView"):
            emit(event, {"error": "You may not see this."})
            return None
        if not current_app.config.get("REDIS_URL"):
            emit(event, {"error": "Reading from a device needs Redis and the shell worker."})
            return None
        try:
            device = db.session.get(Device, int((data or {}).get("device_id")))
        except (TypeError, ValueError):
            device = None
        if device is None or device.removed_at:
            emit(event, {"error": "No such device."})
            return None
        now = time.monotonic()
        if now - _last_asked.get((sid, event), 0) < MIN_SECONDS_BETWEEN:
            emit(event, {"error": "One question at a time: try again in a moment."})
            return None
        _last_asked[(sid, event)] = now
        return device

    def ask(task, *args):
        from .worker import celery

        celery.send_task(task, queue=shell.QUEUE, expires=30, args=[request.sid, *args])

    @socketio.on("device_wan")
    def device_wan(data):
        device = device_for(data, "device_wan_result")
        if device:
            ask(TASK_WAN, device.id)

    @socketio.on("device_log")
    def device_log(data):
        service = (data or {}).get("service")
        if service not in SERVICE_LOGS:
            emit("device_log_result", {"service": service, "error": "No such service."})
            return
        device = device_for(data, "device_log_result")
        if device:
            ask(TASK_LOG, device.id, service)


# ------------------------------------------------------------------ worker side

def _read(app, db, device_id, command):
    from . import jobs

    with app.app_context():
        try:
            with jobs._connect(device_id) as conn:
                db.session.commit()  # a host key pinned on first connect
                return conn.run(command, sudo=True, quiet=True, check=False)
        finally:
            db.session.remove()


def read_wan(app, db, sid, device_id):
    try:
        result = parse_wan(_read(app, db, device_id, WAN_SCRIPT))
    except Exception as e:
        logger.warning("Reading the WAN state of device %s failed: %s", device_id, e)
        result = {"error": f"Could not read the device: {e}"}
    shell._emit("device_wan_result", {"device_id": device_id, **result}, sid)


def read_log(app, db, sid, device_id, service):
    try:
        result = parse_log(_read(app, db, device_id, log_command(service)))
    except Exception as e:
        logger.warning("Reading the %s log of device %s failed: %s", service, device_id, e)
        result = {"error": f"Could not read the device: {e}"}
    shell._emit("device_log_result", {"device_id": device_id, "service": service, **result}, sid)
