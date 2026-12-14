#!/bin/bash
# Keep the web side of this server away from the VEPs: drop every new connection
# that arrives on the tunnel interface for the ports Traefik listens on. The worker
# still reaches the devices: that traffic starts here and leaves through wg0.
#
#   sudo deploy/wg-guard.sh            # add the rules (safe to run again)
#   sudo deploy/wg-guard.sh remove
#   sudo deploy/wg-guard.sh check      # exit 1 when a rule is missing
#
# Two places, because a published Docker port is forwarded (DOCKER-USER, matched on
# the port the client dialled) and anything else is delivered locally (INPUT):
# Docker's userland proxy, which IPv6 uses by default, and a Traefik on the host
# network. Note this closes those ports on wg0 for everything behind Traefik, not
# just the console.
set -euo pipefail

INTERFACE="${WG_INTERFACE:-wg0}"
PORTS="${WEB_PORTS:-80 443}"
ACTION="${1:-add}"
missing=0

rule() {  # rule <iptables|ip6tables> <chain> <match...>
  local tool=$1 chain=$2; shift 2
  if ! $tool -nL "$chain" >/dev/null 2>&1; then
    # No DOCKER-USER chain: Docker does not forward for this family (IPv6 is off in
    # Docker by default), so there is nothing to close there. INPUT always exists.
    [ "$chain" = DOCKER-USER ] && return
    echo "$tool: cannot read chain $chain (run as root)" >&2; missing=1; return
  fi
  case "$ACTION" in
    add)    $tool -C "$chain" "$@" >/dev/null 2>&1 || $tool -I "$chain" 1 "$@" ;;
    remove) while $tool -D "$chain" "$@" 2>/dev/null; do :; done ;;
    check)  $tool -C "$chain" "$@" >/dev/null 2>&1 || { echo "missing: $tool $chain $*" >&2; missing=1; } ;;
    *) echo "usage: $0 [add|remove|check]" >&2; exit 2 ;;
  esac
}

for tool in iptables ip6tables; do
  for port in $PORTS; do
    rule $tool INPUT -i "$INTERFACE" -p tcp --dport "$port" -j DROP
    rule $tool DOCKER-USER -i "$INTERFACE" -p tcp -m conntrack --ctorigdstport "$port" --ctdir ORIGINAL -j DROP
  done
done
exit $missing
