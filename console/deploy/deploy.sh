#!/bin/bash
# Set up and start the production console on an orchestration server. It asks for
# what it cannot work out, and is safe to run again: answers given before are the
# defaults, and keys and passwords that exist are kept.
#
#   make configure     # lay out /opt/ncubed/servers/vep-console and write its env
#   make deploy        # configure, close wg0, build and start
#
# The repo can be cloned anywhere. This makes the ncubed layout around it:
#
#   /opt/ncubed/servers/vep-console/
#     app -> <this checkout>/console     compose runs from here
#     env/                               .env (into the containers) and compose.env
#                                        (for compose; app/.env links to it), outside git
#     volumes/database/                  the data
set -euo pipefail

SRC_DIR="$(cd "$(dirname "$(realpath "$0")")/.." && pwd -P)"
BASE_DIR="${VEP_CONSOLE_HOME:-/opt/ncubed/servers/vep-console}"
APP_DIR="$BASE_DIR/app"
ENV_DIR="$BASE_DIR/env"
VOLUMES_DIR="$BASE_DIR/volumes"
# The update packages the console offers: the ones in this checkout.
UPDATES_DIR="$(dirname "$SRC_DIR")/opt/ncubed/updates"
ENV_FILE="$ENV_DIR/.env"
COMPOSE_ENV="$ENV_DIR/compose.env"
ORCH_CONFIG=/etc/ncubed/config/orchestration.yaml
START=1
[ "${1:-}" = "--configure-only" ] && START=0

if [ -t 1 ]; then B=$'\e[1m'; DIM=$'\e[2m'; RED=$'\e[31m'; GRN=$'\e[32m'; YLW=$'\e[33m'; N=$'\e[0m'
else B=; DIM=; RED=; GRN=; YLW=; N=; fi
step() { printf '\n%s== %s%s\n' "$B" "$1" "$N"; }
ok()   { printf '  %sok%s    %s\n' "$GRN" "$N" "$1"; }
warn() { printf '  %swarn%s  %s\n' "$YLW" "$N" "$1"; }
die()  { printf '  %sstop%s  %s\n' "$RED" "$N" "$1" >&2; exit 1; }
note() { printf '  %s%s%s\n' "$DIM" "$1" "$N"; }

ask() {  # ask <variable> <question> [default]: empty answer takes the default
  local answer
  while true; do
    read -r -p "  $2${3:+ [$3]}: " answer || die "No input."
    answer="${answer:-${3:-}}"
    [ -n "$answer" ] && break
    echo "  A value is needed."
  done
  printf -v "$1" '%s' "$answer"
}
confirm() {  # confirm <question> <default y|n>
  local answer hint="[y/N]"; [ "$2" = y ] && hint="[Y/n]"
  read -r -p "  $1 $hint: " answer || die "No input."
  case "${answer:-$2}" in [yY]*) return 0 ;; *) return 1 ;; esac
}
current() {  # current <file> <KEY>: the value in an env file written here, or nothing
  [ -f "$1" ] || return 0
  local value
  value="$(grep -m1 "^$2=" "$1" | cut -d= -f2- || true)"
  value="${value#\'}"; printf '%s' "${value%\'}"
}
random_hex()    { head -c "$1" /dev/urandom | od -An -tx1 | tr -d ' \n'; }
random_fernet() { head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '\n'; }
as_root() { if [ "$(id -u)" -eq 0 ]; then "$@"; else sudo "$@"; fi; }
port_busy() { ss -ltnH "sport = :$1" 2>/dev/null | grep -q .; }

# ---------------------------------------------------------------------------
step "Checks"
command -v docker >/dev/null || die "Docker is not installed."
docker compose version >/dev/null 2>&1 || die "The Docker Compose plugin is not installed."
docker info >/dev/null 2>&1 || die "Cannot talk to Docker as $(id -un): add the user to the docker group, or run this as root."
command -v python3 >/dev/null || die "python3 is needed (to check the Authentik keys)."
ok "Docker and Compose"

note "Console code: $SRC_DIR"
if [ -L "$APP_DIR" ]; then
  linked="$(realpath -m "$APP_DIR")"
  if [ "$linked" = "$SRC_DIR" ]; then ok "$APP_DIR links here"
  else
    warn "$APP_DIR links to another checkout: $linked"
    confirm "Point it at this checkout instead?" n || die "Run make from $linked, or remove the link."
  fi
elif [ -e "$APP_DIR" ]; then
  die "$APP_DIR exists and is not a link. Move it away first; env/ and volumes/ next to it are kept."
else note "Will create $APP_DIR as a link to it, with env/ and volumes/ next to it."
fi

if [ -d "$UPDATES_DIR" ]; then
  newest="$(find "$UPDATES_DIR" -mindepth 1 -maxdepth 1 -type d -name '[0-9]*' -printf '%f\n' | sort | tail -1)"
  ok "Update packages: $UPDATES_DIR (newest: ${newest:-none})"
else
  die "No update packages at $UPDATES_DIR: the console folder must stay inside its vep-orch-tools checkout."
fi

if [ "$START" = 1 ]; then
  docker network inspect netcube >/dev/null 2>&1 \
    || die "The Docker network 'netcube' does not exist. Traefik creates it: start Traefik first."
  ok "Network netcube (Traefik)"
  dir=/opt/ncubed/ansible/inventories
  if [ -d "$dir" ]; then ok "$dir"
  else
    warn "$dir does not exist: Docker would create it empty, owned by root."
    note "The attestation-sync service writes it (server/install.sh of this repo)."
    confirm "Continue without it?" n || die "Install it first."
  fi
  ip link show wg0 >/dev/null 2>&1 && ok "Tunnel interface wg0" \
    || warn "No wg0 interface here: the worker will not reach any VEP."
fi

# ---------------------------------------------------------------------------
step "Settings"
if [ -f "$ENV_FILE" ]; then note "Found $ENV_FILE: its values are the defaults; keys and passwords are kept."
else note "Nothing here yet: keys and passwords are generated."; fi

ask DNS_NAME "Host name of the console (as Traefik routes it)" "$(current "$COMPOSE_ENV" DNS_NAME)"
case "$DNS_NAME" in *://*|*/*|*" "*) die "Give the bare host name, like vep-console.example.ncubed.io." ;; esac
ask SERVER_NAME "Name of this server, shown in the header" \
  "$(v="$(current "$ENV_FILE" VEP_CONSOLE_SERVER_NAME)"; echo "${v:-$(hostname -s)}")"

deny_default="$(current "$ENV_FILE" VEP_CONSOLE_DENY_NETWORKS)"
if [ -z "$deny_default" ] && [ -r "$ORCH_CONFIG" ]; then
  v4="$(sed -n "s/^IPV4_PREFIX:[[:space:]]*[\"']\{0,1\}\([0-9]*\.[0-9]*\)[\"']\{0,1\}.*/\1/p" "$ORCH_CONFIG" | head -1)"
  v6="$(sed -n "s/^IPV6_SUPERNET:[[:space:]]*[\"']\{0,1\}\([0-9a-fA-F:\/]*\)[\"']\{0,1\}.*/\1/p" "$ORCH_CONFIG" | head -1)"
  deny_default="${v4:+$v4.0.0/16}${v4:+${v6:+,}}${v6}"
  [ -n "$deny_default" ] && note "Tunnel ranges read from $ORCH_CONFIG."
fi
ask DENY_NETWORKS "VEP tunnel ranges that never get a page (comma separated)" "${deny_default:-100.69.0.0/16,fd69::/64}"
python3 - "$DENY_NETWORKS" <<'PY' || die "Not a list of networks like 100.69.0.0/16,fd69::/64."
import ipaddress, sys
[ipaddress.ip_network(n.strip()) for n in sys.argv[1].split(",")]
PY

step "Sign-in (Authentik)"
note "This server does not call Authentik: the browser carries the token and the console"
note "checks it with Authentik's public keys. The provider in Authentik needs:"
note "  a signing key selected, redirect URI https://$DNS_NAME/oidc/callback,"
note "  scopes openid, email and profile."
ask AUTHENTIK_HOST "Authentik address" "$(v="$(current "$ENV_FILE" AUTHENTIK_HOST)"; echo "${v:-https://}")"
AUTHENTIK_HOST="${AUTHENTIK_HOST%/}"
case "$AUTHENTIK_HOST" in https://?*) ;; *) die "Give the address with https://, like https://authentik.example.ncubed.io." ;; esac
ask AUTHENTIK_APP_SLUG "Slug of the application in Authentik" \
  "$(v="$(current "$ENV_FILE" AUTHENTIK_APP_SLUG)"; echo "${v:-vep-console}")"
ask AUTHENTIK_CLIENT_ID "Client ID of the provider" "$(current "$ENV_FILE" AUTHENTIK_CLIENT_ID)"
ask ADMIN_GROUP "Authentik group for Admin" \
  "$(v="$(current "$ENV_FILE" VEP_CONSOLE_OIDC_ADMIN_GROUP)"; echo "${v:-vep-console-admins}")"
ask OPERATOR_GROUP "Authentik group for Operator" \
  "$(v="$(current "$ENV_FILE" VEP_CONSOLE_OIDC_OPERATOR_GROUP)"; echo "${v:-vep-console-operators}")"

check_jwks() {  # one line of JSON on stdout, or exit 1 with the reason on stderr
  python3 -c '
import json, sys
try:
    jwks = json.loads(sys.stdin.read())
    keys = jwks["keys"]
    assert keys, "it holds no keys"
    assert all(k.get("kty") in ("RSA", "EC") for k in keys), "only RSA and EC keys are accepted"
    assert not any(set(k) & {"d", "p", "q", "k"} for k in keys), "it holds a PRIVATE key: use the jwks URL"
except Exception as e:
    sys.exit(f"  not usable: {e}")
print(json.dumps(jwks, separators=(",", ":")))'
}
JWKS="$(current "$ENV_FILE" AUTHENTIK_JWKS)"
jwks_url="$AUTHENTIK_HOST/application/o/$AUTHENTIK_APP_SLUG/jwks/"
if [ -n "$JWKS" ] && confirm "Keep the Authentik keys that are stored?" y; then :
else
  JWKS=
  echo "  On a machine that can reach Authentik:  curl -s $jwks_url"
  while [ -z "$JWKS" ]; do
    read -r -p "  Paste the output on one line, or give the path of a file holding it: " answer || die "No input."
    if [ -f "$answer" ]; then JWKS="$(check_jwks < "$answer")" || JWKS=
    else JWKS="$(printf '%s' "$answer" | check_jwks)" || JWKS=; fi
  done
  ok "$(printf '%s' "$JWKS" | python3 -c 'import json,sys; k=json.load(sys.stdin)["keys"]; print(len(k), "key(s):", ", ".join(x.get("kid","no kid")[:16] for x in k))')"
fi
case "$JWKS" in *\'*) die "The keys contain a quote character, which the env file cannot hold." ;; esac

# Kept when they exist. Postgres stores its password when the volume is first made,
# and the master key is the only way to read the stored device login.
SECRET_KEY="$(current "$ENV_FILE" VEP_CONSOLE_SECRET_KEY)";  SECRET_KEY="${SECRET_KEY:-$(random_hex 48)}"
MASTER_KEY="$(current "$ENV_FILE" VEP_CONSOLE_MASTER_KEY)";  new_master=0
[ -n "$MASTER_KEY" ] || { MASTER_KEY="$(random_fernet)"; new_master=1; }
PG_PASSWORD="$(current "$ENV_FILE" POSTGRES_PASSWORD)";      PG_PASSWORD="${PG_PASSWORD:-$(random_hex 24)}"
REDIS_PASSWORD="$(current "$ENV_FILE" REDIS_PASSWORD)";      REDIS_PASSWORD="${REDIS_PASSWORD:-$(random_hex 24)}"
CONCURRENCY="$(current "$ENV_FILE" VEP_CONSOLE_WORKER_CONCURRENCY)"
SYSLOG="$(current "$ENV_FILE" VEP_CONSOLE_AUDIT_SYSLOG)"

# The worker (host network) reaches Postgres and Redis on these 127.0.0.1 ports.
PG_PORT="$(current "$COMPOSE_ENV" PG_PORT)";       PG_PORT="${PG_PORT:-55432}"
REDIS_PORT="$(current "$COMPOSE_ENV" REDIS_PORT)"; REDIS_PORT="${REDIS_PORT:-56379}"
running="$([ -e "$APP_DIR/compose.yml" ] && cd "$APP_DIR" && docker compose ps -q 2>/dev/null | head -1 || true)"
if [ -z "$running" ]; then
  while port_busy "$PG_PORT"; do ask PG_PORT "Port $PG_PORT on 127.0.0.1 is taken. Port for Postgres" "$((PG_PORT + 1))"; done
  while port_busy "$REDIS_PORT"; do ask REDIS_PORT "Port $REDIS_PORT on 127.0.0.1 is taken. Port for Redis" "$((REDIS_PORT + 1))"; done
fi

# ---------------------------------------------------------------------------
step "Layout and settings"
if ! mkdir -p "$ENV_DIR" "$VOLUMES_DIR/database" 2>/dev/null || [ ! -w "$BASE_DIR" ] || [ ! -w "$ENV_DIR" ]; then
  note "Creating $BASE_DIR needs root."
  as_root mkdir -p "$ENV_DIR" "$VOLUMES_DIR/database"
  as_root chown "$(id -u):$(id -g)" "$BASE_DIR" "$ENV_DIR" "$VOLUMES_DIR"
fi
ln -sfn "$SRC_DIR" "$APP_DIR"
ok "$APP_DIR -> $SRC_DIR"
ok "$VOLUMES_DIR/database"
stamp="$(date +%Y%m%d-%H%M%S)"
for f in "$ENV_FILE" "$COMPOSE_ENV"; do [ -f "$f" ] && cp -p "$f" "$f.$stamp.bak"; done
umask 077
cat > "$ENV_FILE" <<ENV
# vep-console runtime environment, given to the containers. Written by
# deploy/deploy.sh on $stamp; run "make configure" to change it. .env.example in the
# repo explains every value.
VEP_CONSOLE_SECRET_KEY=$SECRET_KEY
VEP_CONSOLE_MASTER_KEY=$MASTER_KEY

POSTGRES_USER=vep_console
POSTGRES_DB=vep_console
POSTGRES_PASSWORD=$PG_PASSWORD
REDIS_PASSWORD=$REDIS_PASSWORD

AUTHENTIK_HOST=$AUTHENTIK_HOST
AUTHENTIK_APP_SLUG=$AUTHENTIK_APP_SLUG
AUTHENTIK_CLIENT_ID=$AUTHENTIK_CLIENT_ID
AUTHENTIK_JWKS='$JWKS'
VEP_CONSOLE_OIDC_ADMIN_GROUP=$ADMIN_GROUP
VEP_CONSOLE_OIDC_OPERATOR_GROUP=$OPERATOR_GROUP

VEP_CONSOLE_DENY_NETWORKS=$DENY_NETWORKS
VEP_CONSOLE_SERVER_NAME=$SERVER_NAME
VEP_CONSOLE_WORKER_CONCURRENCY=${CONCURRENCY:-30}
${SYSLOG:+VEP_CONSOLE_AUDIT_SYSLOG=$SYSLOG}
ENV
cat > "$COMPOSE_ENV" <<ENV
# For the compose file itself (app/.env links here). Written by deploy/deploy.sh.
DNS_NAME=$DNS_NAME
POSTGRES_USER=vep_console
POSTGRES_DB=vep_console
POSTGRES_PASSWORD=$PG_PASSWORD
REDIS_PASSWORD=$REDIS_PASSWORD
PG_PORT=$PG_PORT
REDIS_PORT=$REDIS_PORT
# The update packages of the checkout that app/ links to.
UPDATES_DIR=$UPDATES_DIR
ENV
chmod 600 "$ENV_FILE" "$COMPOSE_ENV"
# Compose reads app/.env for the values in compose.yml. Absolute: app is itself a
# link, so a relative one would be looked up from the checkout.
ln -sfn "$COMPOSE_ENV" "$APP_DIR/.env"
ok "$ENV_FILE"
ok "$COMPOSE_ENV"
ok "$APP_DIR/.env -> $COMPOSE_ENV"
(cd "$APP_DIR" && docker compose config -q) || die "Compose does not accept these settings."
ok "Compose accepts them"
if [ "$new_master" = 1 ]; then
  printf '\n  %sKeep a copy of this master key outside this server.%s Without it the stored\n' "$B" "$N"
  printf '  device login cannot be read after a restore:\n\n      %s\n\n' "$MASTER_KEY"
  read -r -p "  Press Enter when it is saved. " _ || true
fi

if [ "$START" = 0 ]; then
  printf '\nConfigured, nothing started. "make up" starts it; "make deploy" also closes wg0 first.\n'; exit 0
fi

# ---------------------------------------------------------------------------
step "Closing the web ports on the VEP tunnel"
note "Drops connections that arrive on wg0 for the ports Traefik listens on, so no VEP"
note "can reach the console (or anything else behind Traefik on this server)."
unit=/etc/systemd/system/vep-console-wg-guard.service
if confirm "Install and start the firewall rules now? (needs root)" y; then
  ask WEB_PORTS "Ports Traefik listens on" "$(v="$(sed -n 's/^Environment="\{0,1\}WEB_PORTS=\([0-9 ]*\)"\{0,1\}$/\1/p' "$unit" 2>/dev/null)"; echo "${v:-80 443}")"
  case "$WEB_PORTS" in *[!0-9\ ]*) die "Give port numbers separated by spaces, like: 80 443" ;; esac
  sed -e "s|/opt/ncubed/servers/vep-console/app|$APP_DIR|g" \
      -e "s|^\[Service\]|[Service]\nEnvironment=\"WEB_PORTS=$WEB_PORTS\"|" \
      "$APP_DIR/deploy/vep-console-wg-guard.service" | as_root tee "$unit" >/dev/null
  as_root systemctl daemon-reload
  as_root systemctl enable -q vep-console-wg-guard
  as_root systemctl restart vep-console-wg-guard
  as_root env WEB_PORTS="$WEB_PORTS" "$APP_DIR/deploy/wg-guard.sh" check \
    && ok "Rules in place for ports $WEB_PORTS (kept across reboots by vep-console-wg-guard)" \
    || die "The rules are not all in place; see the lines above."
else
  warn "Skipped. Until they are in place only the console's own refusal of"
  warn "$DENY_NETWORKS stands between the VEPs and it. Later: make firewall"
fi

# ---------------------------------------------------------------------------
step "Building and starting"
cd "$APP_DIR"
docker compose up -d --build --remove-orphans
printf '  Waiting for the console to answer'
state=
for _ in $(seq 1 60); do
  state="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' vep-console 2>/dev/null || true)"
  [ "$state" = healthy ] && break
  printf '.'; sleep 3
done
echo
if [ "$state" != healthy ]; then
  docker compose ps -a
  die "The console did not become healthy (now: ${state:-not running}). Look at: make logs"
fi
ok "The console is running"
migrate="$(docker compose ps -a --format '{{.Service}} {{.ExitCode}}' | awk '$1=="migrate"{print $2}')"
[ "${migrate:-0}" = 0 ] || warn "The database step ended with exit code $migrate: docker compose logs migrate"

step "Done"
cat <<DONE
  Open        https://$DNS_NAME
  First time  sign in as a member of '$ADMIN_GROUP', then set the account the
              worker uses on the VEPs under Configuration > Device login.
  Check       from a VEP, this must time out:
                curl -m 5 -k https://<this server's wg0 address>/
  Later       make status | make logs | make up (after a git pull)
DONE
