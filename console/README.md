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
| `app/rollouts.py` | An action on several devices: batches of 1, 5, 30, secondaries first, halt on failure. |

## Run it locally

    docker compose -f compose.dev.yml up --build

http://localhost:5050, users `admin`, `operator`, `viewer` (password = name). The
fleet is three containers that answer SSH like a VEP (`dev/fake-vep`) plus one
address that never answers. Tests and lint:

    t() { docker compose -f compose.dev.yml run --rm --no-deps -e VEP_CONSOLE_DATABASE_URI=sqlite:// \
      -e REDIS_PASSWORD= "$@" vep-console sh -c "python -m pytest -q -p no:cacheprovider && ruff check --no-cache ."; }
    t                               # development set-up (local users)
    t -e VEP_CONSOLE_TEST_OIDC=1    # as in production: the Authentik sign-in

## How it is split

- **vep-console** (web): pages and the live log. Reached through Traefik only: it
  publishes no port, has no route to the devices and never reads the device login.
- **worker**: runs the tasks. The only container that reaches the VEPs, so it is on
  the host's network (`wg0` is in the server's root namespace). It listens on
  nothing and runs as uid 10001 without extra capabilities.
- **beat**: starts the scheduled checks and moves rollouts to their next batch.
- **postgres**, **redis**: private network; published on 127.0.0.1 only, for the worker.

## Sign-in

The orchestration server has no route to Authentik, so the app never calls it
(`app/oidc.py`). The browser goes to Authentik and comes back with an ID token; the
app checks its signature against Authentik's public keys, which are pasted into
`env/.env` (`AUTHENTIK_JWKS`), and its issuer, audience, expiry and nonce. There
is no client secret. Paste the keys again when the provider's signing key changes.

In Authentik: an OAuth2/OpenID provider with a **signing key selected** (without one
Authentik signs with the client secret, which this app refuses), redirect URI
`https://<DNS_NAME>/oidc/callback`, scopes `openid email profile`.

| Role | Comes from | May |
| --- | --- | --- |
| Viewer | anyone who can sign in | see the fleet, tasks and rollouts |
| Operator | Authentik group `VEP_CONSOLE_OIDC_OPERATOR_GROUP` | also run actions, stop tasks and rollouts |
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

## Production

Clone this repo anywhere on the orchestration server, then in `console/`:

    make configure    # lay out /opt/ncubed/servers/vep-console and ask for the settings
    make up           # build and start, from /opt/ncubed/servers/vep-console/app

`make configure` creates the ncubed layout around the checkout:

    /opt/ncubed/servers/vep-console/
      app -> <checkout>/console    a link; compose runs from here
      env/                         .env (for the containers) and compose.env (for
                                   compose; app/.env links to it), outside git
      volumes/database/            the data

The update packages the console offers are the ones in the checkout
(`opt/ncubed/updates`), not `/opt/ncubed/updates` on the server: a new version shows
up after a `git pull`, without a restart.

It asks for the host name and the Authentik settings and generates the keys and
passwords. Run it again to change a setting: earlier answers are the defaults, and
existing keys and passwords are kept. `make deploy` does both steps and installs the
firewall rules for `wg0` in between. After a `git pull`: `make up`. `make` lists the
rest (`status`, `logs`, `stop`).

Then sign in as an admin and set **Configuration → Device login**: the account that
`ANSIBLE_USER` / `ANSIBLE_PASSWORD` held. It is stored encrypted with
`VEP_CONSOLE_MASTER_KEY`.

## Not here yet

- Configure SNMP, install VEP firmware and sync update packages (the playbooks still do these).
- Device approval stays on the attestation server.
- The device login is one shared password; SSH keys per worker are the next step.
