output "ssh" {
  description = "How to reach each VM (user nc-admin)"
  value = merge(
    { for name, vm in local.vms : name => "ssh -p ${vm.ssh_port} nc-admin@${cloudstack_network.mgmt.source_nat_ip}" },
    { das = "ssh -p ${local.das.ssh_port} nc-admin@${cloudstack_network.wan.source_nat_ip}" },
  )
}

output "wan_addresses" {
  description = "Addresses on the WAN network: what the DAS must hand out for the orchestration servers"
  value = merge(
    { for name, vm in local.vms : name => vm.wan_ip },
    { das = local.das.ip },
  )
}

output "orch_ipv6_supernets" {
  description = "The tunnel range of each orchestration server, to register at the DAS"
  value       = { for name, vm in local.orchs : name => vm.ipv6_supernet }
}
