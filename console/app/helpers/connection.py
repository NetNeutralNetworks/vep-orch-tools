"""An SSH session on one VEP: run commands (also as root, also inside the WAN
namespace that has internet), copy files. Every connection goes through
helpers/ssh.py, so the device's host key is pinned on first use and checked after.
"""
import logging
import shlex

from scp import SCPClient

from . import ssh

logger = logging.getLogger(__name__)


class CommandFailed(Exception):
    def __init__(self, command, code, output):
        self.command, self.code, self.output = command, code, output
        super().__init__(f"exit code {code}: {command}")


class DeviceConnection:
    def __init__(self, host, user, password, **ssh_options):
        self.host, self.user, self.password = host, user, password
        self.ssh = ssh.connect(host, user, password, **ssh_options)
        self._sudo = None
        self._netns = None

    def close(self):
        try:
            self.ssh.close()
        except Exception:
            logger.warning("Error closing SSH connection to %s", self.host, exc_info=True)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
        return False

    def _exec(self, command, stdin_text=None, on_line=None):
        """Run ``command``; (exit code, output). stderr is folded into the output, in
        order. ``on_line`` gets each line as it arrives."""
        channel = self.ssh.get_transport().open_session()
        channel.set_combine_stderr(True)
        channel.exec_command(command)
        if stdin_text is not None:
            channel.sendall(stdin_text.encode())
        channel.shutdown_write()
        chunks, pending = [], b""
        while True:
            data = channel.recv(4096)
            if not data:
                break
            chunks.append(data)
            if on_line:
                pending += data
                *lines, pending = pending.split(b"\n")
                for line in lines:
                    on_line(line.decode("utf-8", "replace").rstrip("\r"))
        if on_line and pending:
            on_line(pending.decode("utf-8", "replace"))
        code = channel.recv_exit_status()
        channel.close()
        return code, b"".join(chunks).decode("utf-8", "replace")

    def _sudo_prefix(self):
        """``sudo -n`` when the account may sudo without a password, else the
        password on stdin. Decided once per connection."""
        if self._sudo is None:
            code, _ = self._exec("sudo -n true")
            self._sudo = "nopasswd" if code == 0 else "password"
        return self._sudo

    def run(self, command, *, sudo=False, netns=False, ctx=None, check=True, quiet=False):
        """Run a shell command. ``sudo``: as root. ``netns``: inside the WAN namespace
        the tunnel runs through (the only place with internet; implies sudo). Lines go
        to ``ctx.log`` as they arrive unless ``quiet``. Raises CommandFailed on a
        non-zero exit unless ``check`` is False. Returns the output."""
        shown = command
        stdin_text = None
        wrapped = f"bash -c {shlex.quote(command)}"
        if netns:
            wrapped = f"ip netns exec {shlex.quote(self.active_netns())} {wrapped}"
            sudo = True
        if sudo:
            if self._sudo_prefix() == "nopasswd":
                wrapped = f"sudo -n {wrapped}"
            else:
                wrapped = f"sudo -S -p '' {wrapped}"
                stdin_text = self.password + "\n"
        if ctx and not quiet:
            ctx.log(f"$ {shown}")
        on_line = ctx.log if ctx and not quiet else None
        code, output = self._exec(wrapped, stdin_text, on_line)
        if check and code != 0:
            raise CommandFailed(shown, code, output)
        return output

    def active_netns(self):
        """The namespace the tunnel to this server came up in: the device's own route
        to the internet (as scripts/upgrade-hosts-and-reboot.py finds it)."""
        if self._netns is None:
            _, out = self._exec(
                "ip netns | grep \"$(ip -br addr | grep wg_ | grep -o -e 'WAN[0-9]*' "
                "-e 'ROOT[0-9]*' | head -1)\" | cut -d' ' -f1 | head -1")
            name = out.strip()
            if not name:
                raise CommandFailed("find the active WAN namespace", 1,
                                    "no wg_ interface with a WAN namespace found")
            self._netns = name
        return self._netns

    def put(self, local, remote, recursive=False):
        with SCPClient(self.ssh.get_transport()) as scp:
            scp.put(local, remote, recursive=recursive)

    def reachable_again(self):
        """After a reboot the old session is dead: is the device answering SSH?"""
        return ssh.port_open(self.host)
