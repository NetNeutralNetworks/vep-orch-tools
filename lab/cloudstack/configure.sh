#!/bin/bash
# Ask for the lab's settings and store them in terraform.tfvars next to this script.
# Terraform reads that file by itself; git ignores it (it holds keys and passwords).
#
#   ./configure.sh        # safe to run again: earlier answers are the defaults
set -euo pipefail

cd "$(dirname "$(realpath "$0")")"
FILE=terraform.tfvars

current() {  # current <name>: the value stored for it, or nothing
  [ -f "$FILE" ] || return 0
  sed -n "s/^$1[[:space:]]*=[[:space:]]*\"\(.*\)\"[[:space:]]*$/\1/p" "$FILE" | head -1 \
    | sed -e 's/\\\(["\\]\)/\1/g' -e 's/\([$%]\)\1{/\1{/g'
}
current_token() {  # current_token <1|2>: that entry of orch_tokens
  [ -f "$FILE" ] || return 0
  sed -n 's/^orch_tokens[[:space:]]*=[[:space:]]*\[\(.*\)\][[:space:]]*$/\1/p' "$FILE" \
    | awk -F'"' -v n="$1" '{print $(2 * n)}'
}
current_bool() {  # current_bool <name>: true or false as stored, or nothing
  [ -f "$FILE" ] || return 0
  sed -n "s/^$1[[:space:]]*=[[:space:]]*\(true\|false\)[[:space:]]*$/\1/p" "$FILE" | head -1
}
current_cidrs() {  # current_cidrs <name>: that stored list of ranges, as "a, b"
  [ -f "$FILE" ] || return 0
  sed -n "s/^$1[[:space:]]*=[[:space:]]*\[\(.*\)\][[:space:]]*$/\1/p" "$FILE" | head -1 \
    | tr -d '" ' | sed 's/,/, /g'
}
# "\" and '"' are escaped, and so are Terraform's own "${" and "%{".
quoted() { printf '"%s"' "$(printf '%s' "$1" | sed -e 's/[\\"]/\\&/g' -e 's/\([$%]\){/\1\1{/g')"; }

ask() {  # ask <variable> <question> [default] [required]
  local answer
  while true; do
    read -r -p "  $2${3:+ [$3]}: " answer || { echo; echo "No input." >&2; exit 1; }
    answer="${answer:-${3:-}}"
    [ -n "$answer" ] || [ "${4:-required}" != required ] && break
    echo "  A value is needed."
  done
  printf -v "$1" '%s' "$answer"
}
ask_secret() {  # ask_secret <variable> <question> <current value> [required]: never shown
  local answer hint=""
  [ -n "$3" ] && hint=" [Enter keeps the stored one]"
  while true; do
    read -r -s -p "  $2$hint: " answer || { echo; echo "No input." >&2; exit 1; }
    echo
    answer="${answer:-$3}"
    [ -n "$answer" ] || [ "${4:-required}" != required ] && break
    echo "  A value is needed."
  done
  printf -v "$1" '%s' "$answer"
}
ask_yes_no() {  # ask_yes_no <variable> <question> <true|false>: stores true or false
  local given default=n
  [ "$3" = true ] && default=y
  while true; do
    ask given "$2 (y/n)" "$default"
    case "$given" in
      y|Y|yes) printf -v "$1" true; return ;;
      n|N|no)  printf -v "$1" false; return ;;
    esac
    echo "  Answer y or n."
  done
}
valid_cidr() {  # valid_cidr <text>: is it an IPv4 range like 203.0.113.0/24?
  local octet
  [[ "$1" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})/([0-9]|[12][0-9]|3[0-2])$ ]] || return 1
  for octet in "${BASH_REMATCH[@]:1:4}"; do
    [ "$((10#$octet))" -le 255 ] || return 1
  done
}
ask_cidrs() {  # ask_cidrs <variable> <question> <default>: stores them as "a", "b"
  local given parts cidr ok list
  while true; do
    ask given "$2" "$3"
    IFS=', ' read -r -a parts <<< "$given"
    ok=yes list=""
    for cidr in "${parts[@]}"; do
      if valid_cidr "$cidr"; then
        list+="${list:+, }\"$cidr\""
      else
        echo "  Not an IPv4 range like 203.0.113.0/24: $cidr"
        ok=no
      fi
    done
    if [ "$ok" = yes ] && [ -n "$list" ]; then break; fi
  done
  printf -v "$1" '%s' "$list"
}
ask_addresses() {  # ask_addresses <variable> <question> <default>: IPv4 addresses, or "none"
  local given parts address ok list
  while true; do
    ask given "$2" "${3:-none}"
    if [ "$given" = none ]; then list=""; break; fi
    IFS=', ' read -r -a parts <<< "$given"
    ok=yes list=""
    for address in "${parts[@]}"; do
      if valid_cidr "$address/32"; then
        list+="${list:+, }\"$address\""
      else
        echo "  Not an IPv4 address like 1.1.1.1: $address"
        ok=no
      fi
    done
    if [ "$ok" = yes ] && [ -n "$list" ]; then break; fi
  done
  printf -v "$1" '%s' "$list"
}

[ -f "$FILE" ] && echo "Found $FILE: its values are the defaults."

echo "CloudStack"
stored_url="$(current api_url)"
ask ADDRESS "Management server address (host name, or the full API URL)" "$stored_url"
case "$ADDRESS" in
  http://*|https://*) API_URL="$ADDRESS" ;;
  *) API_URL="https://$ADDRESS/client/api" ;;
esac
ask_secret API_KEY "API key" "$(current api_key)"
ask_secret SECRET_KEY "Secret key" "$(current secret_key)"
v="$(current project)";          ask PROJECT "Project" "${v:-vep-lab}"
v="$(current_bool create_project)"; ask_yes_no CREATE_PROJECT "Create this project? Answer n if it exists already" "${v:-false}"
v="$(current zone)";             ask ZONE "Zone" "${v:-DC0002}"
v="$(current service_offering)"; ask OFFERING "Service offering for the VMs" "${v:-M Instance}"
v="$(current server_template)";  ask SERVER_TEMPLATE "Template for the DAS host and orchestration servers" "${v:-Ubuntu Server 24.04 LTS}"
v="$(current vep_template)";     ask VEP_TEMPLATE "Template for the VEPs (Ubuntu 22.04)" "${v:-Ubuntu Server 22.04 LTS}"
v="$(current_cidrs admin_cidrs)"; ask_cidrs ADMIN_CIDRS "Ranges that may reach the SSH ports (comma separated)" "${v:-10.0.0.0/8, 192.168.0.0/16}"
v="$(current_cidrs vep_cidrs)";   ask_cidrs VEP_CIDRS "Ranges that may reach WireGuard on the orchestration servers" "${v:-0.0.0.0/0}"
v="$(current_cidrs dns_servers)"; ask_addresses DNS_SERVERS "DNS servers for the VMs (none: what CloudStack hands out)" "$v"

echo "The lab"
ask_secret LAB_PASSWORD "Password for nc-admin on every VM" "$(current lab_password)"
case "$LAB_PASSWORD" in *[[:space:]]*) echo "  The password cannot hold spaces." >&2; exit 1 ;; esac
ask_secret GITHUB_PAT "GitHub token that may read vep-orch-tools (empty if public)" "$(current github_pat)" optional
v="$(current repo_ref)";         ask REPO_REF "Branch or tag of vep-orch-tools" "${v:-feature/fleet-console}"
ask_secret TOKEN1 "DAS token of orch-1 (empty for now)" "$(current_token 1)" optional
ask_secret TOKEN2 "DAS token of orch-2 (empty for now)" "$(current_token 2)" optional

[ -f "$FILE" ] && cp -p "$FILE" "$FILE.bak"
umask 077
cat > "$FILE" <<TFVARS
# Written by configure.sh; run it again to change a value. Not in git.
api_url          = $(quoted "$API_URL")
api_key          = $(quoted "$API_KEY")
secret_key       = $(quoted "$SECRET_KEY")
project          = $(quoted "$PROJECT")
create_project   = $CREATE_PROJECT
zone             = $(quoted "$ZONE")
service_offering = $(quoted "$OFFERING")
server_template  = $(quoted "$SERVER_TEMPLATE")
vep_template     = $(quoted "$VEP_TEMPLATE")
admin_cidrs      = [$ADMIN_CIDRS]
vep_cidrs        = [$VEP_CIDRS]
dns_servers      = [$DNS_SERVERS]
lab_password     = $(quoted "$LAB_PASSWORD")
github_pat       = $(quoted "$GITHUB_PAT")
repo_ref         = $(quoted "$REPO_REF")
orch_tokens      = [$(quoted "$TOKEN1"), $(quoted "$TOKEN2")]
TFVARS
chmod 600 "$FILE"

echo
echo "Stored in $(pwd)/$FILE (API URL: $API_URL)."
echo "Next: terraform init && terraform apply"
