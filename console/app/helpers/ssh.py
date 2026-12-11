"""The one place SSH connections to devices are opened.

Every connection goes through ``connect`` so host-key checking is decided here,
not at each call site. With password auth, connecting to an impostor hands it
the password, so the host key is checked before that:

- a device with a pinned key only connects when the host shows that key;
- a device without one pins the key it sees first (trust on first use);
- anything else must say how to decide (``host_key_policy``); the default
  refuses unknown hosts.
"""
from __future__ import annotations

import base64
import hashlib
import logging

import paramiko

logger = logging.getLogger(__name__)

# Seconds for the TCP connect. 2 was too short for hosts far away or behind a VPN, and
# when the summary connects to many hosts at once.
CONNECT_TIMEOUT = 10


class HostKeyMismatch(paramiko.SSHException):
    """The host showed a different key than the one pinned for it."""

    def __init__(self, host, expected, got):
        self.host, self.expected, self.got = host, expected, got
        super().__init__(
            f"The SSH host key of {host} changed: pinned {expected}, now {got}. Not connecting: "
            "someone may be impersonating this host. If the device was reinstalled, compare "
            f"{got} with 'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub' on its console, then "
            "run Refresh SSH host key on it."
        )


def fingerprint(key: paramiko.PKey) -> str:
    """OpenSSH-style fingerprint (as ``ssh-keygen -l`` prints it)."""
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def key_line(key: paramiko.PKey) -> str:
    """How a pinned key is stored: '<type> <base64>', as in known_hosts."""
    return f"{key.get_name()} {key.get_base64()}"


def parse_key_line(line: str) -> paramiko.PKey:
    key_type, data = line.split()[:2]
    return paramiko.PKey.from_type_string(key_type, base64.b64decode(data))


def line_fingerprint(line: str | None) -> str | None:
    """Fingerprint of a stored key line; never raises (it is shown on pages
    that must keep working, including the one that forgets a bad key)."""
    if not line:
        return None
    try:
        return fingerprint(parse_key_line(line))
    except Exception:
        return "unreadable stored key"


class TrustOnFirstUse(paramiko.MissingHostKeyPolicy):
    """No key pinned yet: accept this one and hand it to ``on_new_key`` to store."""

    def __init__(self, on_new_key):
        self.on_new_key = on_new_key

    def missing_host_key(self, client, hostname, key):
        logger.warning("Pinning the SSH host key of %s on first connect: %s",
                       hostname, fingerprint(key))
        try:
            self.on_new_key(key_line(key))
        except Exception:
            # Not stored means the next connection pins again; don't fail this one.
            logger.exception("Could not store the SSH host key of %s", hostname)


class AskOperator(paramiko.MissingHostKeyPolicy):
    """Ask someone at a terminal whether to trust a host seen for the first time."""

    def __init__(self, confirm):
        self.confirm = confirm  # (hostname, fingerprint) -> bool

    def missing_host_key(self, client, hostname, key):
        if not self.confirm(hostname, fingerprint(key)):
            raise paramiko.SSHException(f"The SSH host key of {hostname} was not accepted.")


class _OnlyThePinnedKey(paramiko.MissingHostKeyPolicy):
    """Reached when the host offers a key of another type than the pinned one."""

    def __init__(self, pinned):
        self.pinned = pinned

    def missing_host_key(self, client, hostname, key):
        raise HostKeyMismatch(hostname, fingerprint(self.pinned), fingerprint(key))


def connect(host, username, password, *, pinned_key=None, on_new_key=None,
            host_key_policy=None, port=22, timeout=CONNECT_TIMEOUT):
    """Open an SSH connection; the caller closes it.

    ``pinned_key``: the stored key line; only that key is accepted.
    ``on_new_key``: with no pin, store the first key seen through this callback.
    ``host_key_policy``: otherwise, how to decide (default: refuse).
    """
    client = paramiko.SSHClient()
    if pinned_key:
        pinned = parse_key_line(pinned_key)
        known_as = host if port == 22 else f"[{host}]:{port}"
        client.get_host_keys().add(known_as, pinned.get_name(), pinned)
        policy = _OnlyThePinnedKey(pinned)
    elif on_new_key:
        policy = TrustOnFirstUse(on_new_key)
    else:
        policy = host_key_policy or paramiko.RejectPolicy()
    client.set_missing_host_key_policy(policy)
    try:
        client.connect(host, port=port, username=username, password=password, timeout=timeout)
    except paramiko.BadHostKeyException as e:
        client.close()
        raise HostKeyMismatch(host, fingerprint(e.expected_key), fingerprint(e.key)) from e
    except Exception:
        client.close()
        raise
    return client


def port_open(host, port=22, timeout=3):
    """Whether the host accepts a TCP connection on its SSH port. No login."""
    import socket

    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
