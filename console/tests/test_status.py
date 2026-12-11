"""What the status check makes of a device's answers."""
from app.jobs import parse_status

OUTPUT = """
##hostname
netcube-7XK2P93
##meta
---
version: 20250723-0002
lowest_previous_version: 20231003-0003
##system
cluster:
  name: utr-core
  member: 2
  size: 2
##status
{"active_namespaces": ["ns_WAN0"], "orchestration_servers": {"a": 1, "b": 0},
 "orch_status": "PARTIAL"}
##os
22.04
##serial
7XK2P93
##platform
VEP1400-X
##bios
3.48.0.9-21
##updates
14
##reboot
yes
##tunnel
WAN0
##wan
ns_WAN0 2
ns_WAN1 1
ns_WAN2 0
##services
ncubed-network active
ncubed-watchdog failed
##vms
ION running
"""


def test_parse_status():
    facts = parse_status(OUTPUT)
    assert facts["hostname"] == "netcube-7XK2P93"
    assert facts["ncubed_version"] == "20250723-0002"
    assert (facts["cluster_name"], facts["cluster_member"], facts["cluster_size"]) == (
        "utr-core", 2, 2)
    assert facts["orch_status"] == "PARTIAL"
    assert facts["wan"] == {"WAN0": "up", "WAN1": "down", "WAN2": "nolink"}
    assert facts["pending_updates"] == 14 and facts["reboot_required"] is True
    assert facts["services"] == {"ncubed-network": "active", "ncubed-watchdog": "failed",
                                 "VM ION": "running"}


def test_parse_status_of_a_device_without_ncubed_files():
    facts = parse_status("##hostname\nvep\n##meta\n##system\n##status\n##updates\n0\n")
    assert facts["ncubed_version"] is None and facts["cluster_size"] is None
    assert facts["pending_updates"] == 0 and facts["wan"] == {}
