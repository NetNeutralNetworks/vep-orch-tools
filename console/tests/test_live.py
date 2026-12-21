"""What the device page makes of a device's WAN answers and logs."""
from app.live import SERVICE_LOGS, log_command, parse_log, parse_wan

OUTPUT = """
##now
1765720000

##endpoints
wg_0_ns_WAN0\tPEER0=\t198.51.100.10:51820
wg_1_ns_WAN1\tPEER1=\t(none)
wg_2_ROOT\tPEER2=\t198.51.100.30:51820

##handshakes
wg_0_ns_WAN0\tPEER0=\t1765719963
wg_1_ns_WAN1\tPEER1=\t0
wg_2_ROOT\tPEER2=\t1765710000

##transfer
wg_0_ns_WAN0\tPEER0=\t48234112\t9123840
wg_1_ns_WAN1\tPEER1=\t0\t1480

##ns ns_WAN0
addr br-WAN_e UP 192.168.1.23/24 fe80::1/64
addr br-WAN_nat UP 100.71.0.1/24
route default via 192.168.1.1 dev br-WAN_e proto dhcp
public 203.0.113.7

##ns ns_WAN1
addr br-WAN_e UP 10.20.0.7/24
route default via 10.20.0.1 dev br-WAN_e
public <html><body>Sign in to this network</body></html>

##ns ns_WAN2
addr br-WAN_e DOWN
route
public
"""


def test_parse_wan():
    wan = parse_wan(OUTPUT)
    first, second, third = wan["namespaces"]
    assert (first["label"], first["public_ip"], first["gateway"]) == (
        "WAN0", "203.0.113.7", "192.168.1.1")
    assert first["addresses"][0] == {"interface": "br-WAN_e", "state": "UP",
                                     "addresses": ["192.168.1.23/24", "fe80::1/64"]}
    tunnel, = first["tunnels"]
    assert (tunnel["name"], tunnel["orch_id"], tunnel["endpoint"]) == (
        "wg_0_ns_WAN0", "0", "198.51.100.10:51820")
    assert tunnel["handshake_age"] == 37 and tunnel["rx"] == 48234112
    # A captive portal's page is not an address; a tunnel that never shook hands.
    assert second["public_ip"] is None
    assert second["tunnels"][0]["endpoint"] is None
    assert second["tunnels"][0]["handshake_age"] is None
    assert third["addresses"] == [] and third["gateway"] is None and third["tunnels"] == []
    assert [t["name"] for t in wan["other_tunnels"]] == ["wg_2_ROOT"]


def test_parse_wan_of_a_device_that_says_nothing():
    assert parse_wan("") == {"namespaces": [], "other_tunnels": []}


def test_log_command_and_parse():
    for service, path in SERVICE_LOGS.items():
        assert path in log_command(service) and f"-u {service}" in log_command(service)
    parsed = parse_log("##file\nline 1\nline 2\n\n##journal\nstarted\n")
    assert parsed == {"file": "line 1\nline 2", "journal": "started"}
