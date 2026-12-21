# VEP fleet console

A web console on the orchestration server: every VEP it manages, and the actions
that were Ansible playbooks, run from a browser with a pre-check, a confirmation
and an audit trail.

The shell, the styling and the task engine come from nc-inflator
(`app/helpers/task_runner.py`, `app/worker.py`, the Tasks pages, `app/audit.py`,
`app/helpers/ssh.py`, the stylesheets). What is specific to VEPs:

| File | What it does |
| --- | --- |
| `app/fleet.py` | Devices come from the inventory that `server/services/attestation-sync.service` writes. A TCP connect to each device's SSH port every minute says whether it answers. |
| `app/jobs.py` | The jobs, one per device over SSH: status, update ncubed software, upgrade packages, reboot, refresh host key. |
| `app/actions.py` | The catalog behind Run action, and the pre-check per device. |
| `app/shell.py` | A live shell on a device, in the browser. |
| `app/live.py` | The device page's live WAN state and service logs. |
| `app/events.py` | Socket.IO: task logs, and the one `disconnect` handler (a second one would replace it). |
| `app/rollouts.py` | An action on several devices: batches of 1, 5, 30, secondaries first, halt on failure. |

**Contents:** [Install](#install-on-an-orchestration-server) ·
[Upgrade and roll back](#upgrade-and-roll-back) · [Back up and restore](#back-up-and-restore) ·
[Troubleshooting](#troubleshooting) · [Run it locally](#run-it-locally) ·
[How it is split](#how-it-is-split) · [Roles](#sign-in)

## Install on an orchestration server

### Before you start

On the server:

- Docker with the Compose plugin, `git`, `make`, `python3`, and an account that may use
  Docker and `sudo`.
- Traefik, running, with the Docker network `netcube` and an entrypoint `websecure`.
- A DNS name for the console that points at this server, and a certificate for it in
  Traefik.
- The server part of this repo (`server/install.sh`, see the [main README](../README.md)):
  the `wg0` tunnel, and the attestation-sync service that writes
  `/opt/ncubed/ansible/inventories/hosts.yaml`. The console takes its devices from that file.

And at hand: access to Authentik, the username and password of the account on the VEPs
(what `ANSIBLE_USER` / `ANSIBLE_PASSWORD` held; it needs `sudo`), and a password manager
for the master key.

**Check first** that no VEP uses another service on this server over the tunnel on port
80 or 443. The install closes those ports on `wg0` for everything behind Traefik.

### 1. Set up Authentik

1. Create an OAuth2/OpenID provider with:
   - a **signing key selected** (without one Authentik signs with the client secret,
     which this app refuses);
   - redirect URI `https://<DNS_NAME>/oidc/callback`;
   - scopes `openid`, `email` and `profile`.
2. Create an application for it. The default slug is `vep-console`.
3. Create the groups `vep-console-admins` and `vep-console-operators` (other names are
   fine, the install asks) and **add yourself to the admin group**.
4. Note the client ID.
5. The server cannot reach Authentik, so fetch the public keys on a machine that can, and
   keep the output:

       curl -s https://<authentik>/application/o/<slug>/jwks/

### 2. Get the code

Anywhere on the server. The install links to this checkout, so leave it where it is:

    git clone https://github.com/NetNeutralNetworks/vep-orch-tools.git
    cd vep-orch-tools/console

Until the console is merged to `main`, add `-b feature/fleet-console` to `git clone`.

### 3. Deploy

    make deploy

It checks the server, asks for the host name and the Authentik values from step 1,
generates the keys and passwords, closes the web ports on `wg0`, then builds and starts
the console. **Store the master key it shows outside this server**: without it the saved
device login cannot be read after a restore.

Use `make deploy` for the first install, not `make configure` and `make up`: those two
don't install the firewall rules.

It is safe to run again: earlier answers are the defaults, and existing keys and passwords
are kept. This is what it creates:

    /opt/ncubed/servers/vep-console/
      app -> <checkout>/console    a link; compose runs from here
      env/                         .env (for the containers) and compose.env (for
                                   compose; app/.env links to it), outside git
      volumes/database/            the data

### 4. Set the device login

Open `https://<DNS_NAME>`, sign in as a member of the admin group, and fill in
**Configuration → Device login**. It is stored encrypted with `VEP_CONSOLE_MASTER_KEY`.

### 5. Check it

- `make status`: every container is up (`migrate` has exited with 0) and it says
  `wg0: web ports closed`.
- From a VEP, this must time out: `curl -m 5 -k https://<this server's wg0 address>/`
- The fleet page lists the VEPs, and within a few minutes shows which answer and what they
  run.
- **Refresh status** works on one VEP, and **Open shell** gives a prompt.

Try the first update on one secondary VEP, not on a whole rollout.

### Day to day

Run `make` in `console/` for the list of commands.

| Command | What it does |
| --- | --- |
| `make status` | The containers, and whether `wg0` is closed |
| `make logs` | Follow the logs |
| `make configure` | Change a setting; `make up` applies it |
| `make up` | Build and start |
| `make firewall` | Apply the `wg0` rules again |
| `make stop` | Stop the console; the data is kept |

The update packages the console offers are the ones in the checkout
(`opt/ncubed/updates`), not `/opt/ncubed/updates` on the server: a new version shows up
after a `git pull`, without a restart.

## Upgrade and roll back

1. Wait until no task or rollout is running. The worker gets 15 minutes to finish its
   jobs; what still runs after that is marked as failed. Open shells are cut.
2. [Make a backup](#back-up-and-restore), and note the current version: `git rev-parse HEAD`.
3. In `console/`:

       git pull
       make up

4. Check `make status`, and try one secondary VEP.

Database changes are applied by the `migrate` container before the app starts.

**To roll back:** `git checkout <the version you noted>`, then `make up`. If the upgrade
added a file to `migrations/versions/`, the older code cannot use the newer database:
check out the old version and restore the backup from before the upgrade.

## Back up and restore

A backup is two things: the database and `env/`. The database without the
`VEP_CONSOLE_MASTER_KEY` in `env/.env` loses the device login. Both hold secrets.

    cd /opt/ncubed/servers/vep-console/app
    umask 077
    docker compose exec -T postgres pg_dump -U vep_console -Fc vep_console > ~/vep-console.dump
    sudo tar -C /opt/ncubed/servers/vep-console -czf ~/vep-console-env.tgz env

Copy both files off the server. To restore the database, **replacing what is there**:

    cd /opt/ncubed/servers/vep-console/app
    docker compose stop vep-console worker shell beat
    docker compose exec -T postgres dropdb -U vep_console --force vep_console
    docker compose exec -T postgres createdb -U vep_console vep_console
    docker compose exec -T postgres pg_restore -U vep_console -d vep_console < ~/vep-console.dump
    make up

On a new server: put `env/` back in `/opt/ncubed/servers/vep-console/` first, run
`make deploy` (it keeps those keys), then restore the database.

## Troubleshooting

`make logs` first.

| What you see | What to do |
| --- | --- |
| `make deploy`: network `netcube` does not exist | Start Traefik first. |
| No devices on the fleet page | Is there a `hosts.yaml` in `/opt/ncubed/ansible/inventories`, and does `ncubed-attestation-sync` run? |
| Devices listed, but none answers | Check `wg show wg0` on the server, and that the `worker` and `beat` containers run. |
| "The device login is not set" | Set it under Configuration → Device login. |
| Signing in fails for everyone | If Authentik's signing key changed, fetch the keys again (step 1.5), run `make configure`, answer no to keeping the stored keys, then `make up`. |
| Signed in, but only as Viewer | Join the Authentik group, sign out and sign in again. |
| "The SSH host key … changed" | Expected after a reinstall: compare the fingerprint on the VEP's own console, then run **Refresh SSH host key**. Otherwise find out why before connecting. |
| "No answer from the shell worker" | Is the `shell` container up, and are all `VEP_CONSOLE_SHELLS` in use? |
| `wg0: NOT closed` | `make firewall`, or `make deploy` if it was never installed. |

## Run it locally

    make dev         # build and start, in the foreground
    make test        # tests (local users, then as in production with Authentik) and lint
    make dev-down    # remove the stack and its data

`make dev` serves http://localhost:5050, users `admin`, `operator`, `viewer` (password =
name). The fleet is three containers that answer SSH like a VEP (`dev/fake-vep`) plus one
address that never answers. The worker and shell services don't reload: restart them after
editing a job, `app/shell.py` or `app/live.py`.

## How it is split

- **vep-console** (web): pages and the live log. Reached through Traefik only: it
  publishes no port, has no route to the devices and never reads the device login.
- **worker**: runs the tasks. It reaches the VEPs, so it is on the host's network
  (`wg0` is in the server's root namespace). It listens on nothing and runs as uid
  10001 without extra capabilities.
- **shell**: holds the live shells and does the device page's live reads (both below).
  Set up like the worker; these two are the only containers that reach the VEPs.
- **beat**: starts the scheduled checks and moves rollouts to their next batch.
- **postgres**, **redis**: private network; published on 127.0.0.1 only, for the
  worker and shell.

## Shell on a device

**Open shell** on a device's page gives a terminal in the browser (`app/shell.py`,
after nc-inflator's vtysh page). The SSH session is held by the `shell` service, not
by the web: keys and output travel through Redis and Socket.IO.

- It signs in with the device login, which may `sudo`. **Operators** and **Admins**
  may open one (`can_shell` on `FleetView` in `config.py`); Viewers may not.
- Opening and closing are in the audit log (who, which device, how long). What is
  typed is not recorded.
- It closes when the browser goes away, after 15 minutes without input, and after 2
  hours at most.
- `VEP_CONSOLE_SHELLS` (20) is how many shells and live reads together can run at once.
  To change it, add it to `env/.env` and run `make up`. `make configure` rewrites that
  file without it, so add it again afterwards.

## Live on the device page

Two panels are read from the device while you look at its page (`app/live.py`),
through the `shell` service, and are not stored:

- **WAN namespaces**: per `ns_WAN*` its public address (what `ifconfig.me` sees from
  inside the namespace, as the watchdog's debug script asks it), its addresses and
  gateway, and the WireGuard tunnels that run over it (`wg_<orch id>_<namespace>`)
  with endpoint, last handshake and traffic.
- **Service logs**: the last 200 lines of a service's log file in `/var/log` and the
  last 50 of its systemd journal.

Everyone who may see the device page may read both, Viewers included.

## Sign-in

The orchestration server has no route to Authentik, so the app never calls it
(`app/oidc.py`). The browser goes to Authentik and comes back with an ID token; the
app checks its signature against Authentik's public keys, which are pasted into
`env/.env` (`AUTHENTIK_JWKS`), and its issuer, audience, expiry and nonce. There
is no client secret. Setting up Authentik is [step 1 of the install](#1-set-up-authentik).

| Role | Comes from | May |
| --- | --- | --- |
| Viewer | anyone who can sign in | see the fleet, tasks and rollouts |
| Operator | Authentik group `VEP_CONSOLE_OIDC_OPERATOR_GROUP` | also run actions, open a shell on a device, stop tasks and rollouts |
| Admin | Authentik group `VEP_CONSOLE_OIDC_ADMIN_GROUP` | also the device login, the audit log, users, Clear |

Groups are read at every sign-in: leaving a group removes the role.

## Closed to the VEPs

The VEPs must never reach the web side. Two locks:

1. **Firewall** (`deploy/wg-guard.sh`): drops new connections arriving on `wg0` for
   the ports Traefik listens on (80 and 443; set `WEB_PORTS` if yours differ), for
   IPv4 and IPv6, both for published Docker ports and for anything on the host. It
   closes those ports on `wg0` for **everything** behind Traefik on this server.
2. **The app** refuses any request whose client address is in
   `VEP_CONSOLE_DENY_NETWORKS` (the tunnel ranges), in case the firewall rule is gone.

Check it from a VEP: `curl -m 5 -k https://<this server's wg0 address>/` must time out.

## Not here yet

- Configure SNMP, install VEP firmware and sync update packages (the playbooks still do these).
- Device approval stays on the attestation server.
- The device login is one shared password; SSH keys per worker are the next step.
