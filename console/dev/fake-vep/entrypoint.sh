#!/bin/bash
# Lay out /opt/ncubed as on a VEP, then run sshd. "systemctl reboot" (the fake one)
# drops /run/reboot: sshd goes away for a while and comes back, like a reboot.
mkdir -p /opt/ncubed/config/local /opt/ncubed/updates /etc/cloud/cloud.cfg.d /etc/netplan
printf -- '---\nversion: %s\nlowest_previous_version: 20221010-1200\n' "${VEP_VERSION:-20260129-0000}" > /opt/ncubed/meta.yaml
echo '{"active_namespaces": ["ns_WAN0"], "orchestration_servers": {"dev": 1}, "orch_status": "FULL"}' > /opt/ncubed/status.json
if [ -n "$VEP_CLUSTER" ]; then
  printf -- '---\ncluster:\n  name: %s\n  member: %s\n  size: 2\n' "${VEP_CLUSTER%%:*}" "${VEP_CLUSTER##*:}" > /opt/ncubed/config/local/system.yaml
fi
echo 7 > /var/tmp/pending-updates
for log in networkd callhome monitoring watchdogd; do
  for i in 1 2 3; do echo "$(date '+%Y-%m-%d %H:%M:%S'),00$i - ncubed $log - INFO - example line $i of the $log log"; done > /var/log/ncubed.$log.log
done
while true; do
  /usr/sbin/sshd -D -e &
  pid=$!
  while [ ! -f /run/reboot ]; do sleep 1; kill -0 $pid 2>/dev/null || break; done
  if [ -f /run/reboot ]; then
    rm -f /run/reboot /var/run/reboot-required
    pkill -x sshd; sleep 12
  fi
done
