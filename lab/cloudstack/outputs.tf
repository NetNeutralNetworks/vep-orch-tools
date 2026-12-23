output "ssh" {
  description = "How to reach each VM (user nc-admin)"
  value = merge(
    { for name, ip in cloudstack_ipaddress.orch_mgmt : name => "ssh nc-admin@${ip.ip_address}" },
    { for name, vep in local.veps : name => "ssh -p ${vep.ssh_port} nc-admin@${cloudstack_network.mgmt.source_nat_ip}" },
    { das = "ssh -p ${local.das.ssh_port} nc-admin@${cloudstack_network.wan.source_nat_ip}" },
  )
}

output "web" {
  description = "http and https of each orchestration server, on its own public address"
  value = { for name, ip in cloudstack_ipaddress.orch_mgmt : name => {
    http  = "http://${ip.ip_address}"
    https = "https://${ip.ip_address}"
  } }
}

output "wan_addresses" {
  description = "Addresses on the WAN network: what the DAS must hand out for the orchestration servers"
  value = merge(
    { for name, vm in local.vms : name => vm.wan_ip },
    { das = local.das.ip },
  )
}

output "orch_public_addresses" {
  description = "The public addresses of each orchestration server. wireguard (udp 51820) is what the DAS must hand out to VEPs outside the lab."
  value = { for name in keys(local.orchs) : name => {
    mgmt      = cloudstack_ipaddress.orch_mgmt[name].ip_address
    wireguard = cloudstack_ipaddress.orch_wan[name].ip_address
  } }
}

output "orch_ipv6_supernets" {
  description = "The tunnel range of each orchestration server, to register at the DAS"
  value       = { for name, vm in local.orchs : name => vm.ipv6_supernet }
}
