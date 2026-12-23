# A lab in CloudStack: one DAS host, two orchestration servers and two VEPs, all in
# one project. The project must exist, unless create_project is set: then it is made
# here, and "terraform destroy" removes it again.
#
#   cp terraform.tfvars.example terraform.tfvars    # fill it in
#   terraform init && terraform apply
#
#   mgmt 10.71.0.0/24   first NIC of the orchestration servers and the VEPs (SSH)
#   wan  10.72.0.0/24   the "internet" of the lab: the DAS host, the UNTRUST side of
#                       each orchestration server and WAN0 of each VEP
#
# Each orchestration server has two public addresses of its own, as a public address
# belongs to one network:
#   on mgmt   all of it goes to the server (static NAT); SSH, http and https are open
#   on wan    WireGuard (udp 51820), for VEPs that are not in the lab
# The VEPs and the DAS host share their network's address, with an SSH port each.
#
# The second NIC is added after a VM exists (cloudstack_nic), so the set-up script
# on each VM waits for it and works out its name itself (cloud-init/*.tftpl).
#
# Not done here: the DAS software. The DAS host gets Docker and a TLS certificate
# (/opt/das/tls) from a CA made here, which the other VMs trust: the VEPs and the
# orchestration servers call the DAS over https and check its certificate.
terraform {
  required_providers {
    cloudstack = {
      source  = "cloudstack/cloudstack"
      version = "0.7.0"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
  }
}

provider "cloudstack" {
  api_url    = var.api_url
  api_key    = var.api_key
  secret_key = var.secret_key
}

locals {
  mgmt_cidr = "10.71.0.0/24"
  wan_cidr  = "10.72.0.0/24"
  wan_gw    = cidrhost(local.wan_cidr, 1)

  # The DNS servers of the VMs: the lab's own if given, else what CloudStack hands
  # out (and, in the UNTRUST namespace, the wan network's router).
  dns         = join(" ", var.dns_servers)
  untrust_dns = length(var.dns_servers) > 0 ? var.dns_servers : [local.wan_gw]

  wireguard_port = 51820 # where an orchestration server listens for its VEPs

  das = { ip = cidrhost(local.wan_cidr, 10), ssh_port = 2210 }

  orchs = {
    "orch-1" = { mgmt_ip = cidrhost(local.mgmt_cidr, 11), wan_ip = cidrhost(local.wan_cidr, 11), ipv6_supernet = "fd71:0:0:1::/64", token = var.orch_tokens[0] }
    "orch-2" = { mgmt_ip = cidrhost(local.mgmt_cidr, 12), wan_ip = cidrhost(local.wan_cidr, 12), ipv6_supernet = "fd71:0:0:2::/64", token = var.orch_tokens[1] }
  }
  veps = {
    "vep-1" = { mgmt_ip = cidrhost(local.mgmt_cidr, 21), wan_ip = cidrhost(local.wan_cidr, 21), ssh_port = 2221 }
    "vep-2" = { mgmt_ip = cidrhost(local.mgmt_cidr, 22), wan_ip = cidrhost(local.wan_cidr, 22), ssh_port = 2222 }
  }
  vms = merge(local.orchs, local.veps)

  repo_url = "https://${var.github_pat == "" ? "" : "x-access-token:${var.github_pat}@"}github.com/NetNeutralNetworks/vep-orch-tools.git"
  das_url  = "https://${local.das.ip}"
  ca_pem   = tls_self_signed_cert.ca.cert_pem

  # Through the resource when the project is made here, so it is there first.
  project = var.create_project ? cloudstack_project.lab[0].name : var.project
}

# ----- Project -----
resource "cloudstack_project" "lab" {
  count        = var.create_project ? 1 : 0
  name         = var.project
  display_text = "VEP lab"
}

# ----- Networks -----
resource "cloudstack_network" "mgmt" {
  name             = "vep-lab-mgmt"
  cidr             = local.mgmt_cidr
  network_offering = var.network_offering
  zone             = var.zone
  project          = local.project
  source_nat_ip    = true
}

resource "cloudstack_network" "wan" {
  name             = "vep-lab-wan"
  cidr             = local.wan_cidr
  network_offering = var.network_offering
  zone             = var.zone
  project          = local.project
  source_nat_ip    = true
}

# Both networks may reach the internet: packages and the repo come from there.
resource "cloudstack_egress_firewall" "mgmt" {
  network_id = cloudstack_network.mgmt.id
  managed    = true
  rule {
    cidr_list = [local.mgmt_cidr]
    protocol  = "all"
  }
}

resource "cloudstack_egress_firewall" "wan" {
  network_id = cloudstack_network.wan.id
  managed    = true
  rule {
    cidr_list = [local.wan_cidr]
    protocol  = "all"
  }
}

# SSH to the VEPs and the DAS host: a port each on their network's public address.
resource "cloudstack_firewall" "mgmt" {
  ip_address_id = cloudstack_network.mgmt.source_nat_ip_id
  managed       = true
  rule {
    cidr_list = var.admin_cidrs
    protocol  = "tcp"
    ports     = [for vep in local.veps : tostring(vep.ssh_port)]
  }
}

resource "cloudstack_firewall" "wan" {
  ip_address_id = cloudstack_network.wan.source_nat_ip_id
  managed       = true
  rule {
    cidr_list = var.admin_cidrs
    protocol  = "tcp"
    ports     = [tostring(local.das.ssh_port)]
  }
}

resource "cloudstack_port_forward" "mgmt" {
  ip_address_id = cloudstack_network.mgmt.source_nat_ip_id
  managed       = true

  dynamic "forward" {
    for_each = local.veps
    content {
      protocol           = "tcp"
      private_port       = 22
      public_port        = forward.value.ssh_port
      virtual_machine_id = cloudstack_instance.vep[forward.key].id
    }
  }
}

resource "cloudstack_port_forward" "wan" {
  ip_address_id = cloudstack_network.wan.source_nat_ip_id
  managed       = true
  forward {
    protocol           = "tcp"
    private_port       = 22
    public_port        = local.das.ssh_port
    virtual_machine_id = cloudstack_instance.das.id
  }
}

# ----- The lab's own CA, and the DAS certificate -----
resource "tls_private_key" "ca" {
  algorithm   = "ECDSA"
  ecdsa_curve = "P256"
}

resource "tls_self_signed_cert" "ca" {
  private_key_pem       = tls_private_key.ca.private_key_pem
  is_ca_certificate     = true
  validity_period_hours = 24 * 365 * 5
  allowed_uses          = ["cert_signing", "crl_signing"]
  subject {
    common_name = "vep-lab CA"
  }
}

resource "tls_private_key" "das" {
  algorithm   = "ECDSA"
  ecdsa_curve = "P256"
}

resource "tls_cert_request" "das" {
  private_key_pem = tls_private_key.das.private_key_pem
  ip_addresses    = [local.das.ip]
  dns_names       = ["das.vep.lab"]
  subject {
    common_name = "das.vep.lab"
  }
}

resource "tls_locally_signed_cert" "das" {
  cert_request_pem      = tls_cert_request.das.cert_request_pem
  ca_private_key_pem    = tls_private_key.ca.private_key_pem
  ca_cert_pem           = tls_self_signed_cert.ca.cert_pem
  validity_period_hours = 24 * 365 * 2
  allowed_uses          = ["digital_signature", "key_encipherment", "server_auth"]
}

# ----- DAS host -----
resource "cloudstack_instance" "das" {
  name             = "vep-lab-das"
  service_offering = var.service_offering
  network_id       = cloudstack_network.wan.id
  template         = var.server_template
  zone             = var.zone
  project          = local.project
  ip_address       = local.das.ip
  root_disk_size   = 20
  expunge          = true

  user_data = base64encode(templatefile("${path.module}/cloud-init/das.yaml.tftpl", {
    password = var.lab_password
    dns      = local.dns
    ca_pem   = local.ca_pem
    cert_pem = tls_locally_signed_cert.das.cert_pem
    key_pem  = tls_private_key.das.private_key_pem
  }))
}

# ----- Orchestration servers -----
resource "cloudstack_instance" "orch" {
  for_each         = local.orchs
  name             = "vep-lab-${each.key}"
  service_offering = var.service_offering
  network_id       = cloudstack_network.mgmt.id
  template         = var.server_template
  zone             = var.zone
  project          = local.project
  ip_address       = each.value.mgmt_ip
  root_disk_size   = 40
  expunge          = true

  user_data = base64encode(templatefile("${path.module}/cloud-init/orch.yaml.tftpl", {
    name          = each.key
    password      = var.lab_password
    dns           = local.dns
    untrust_dns   = local.untrust_dns
    ca_pem        = local.ca_pem
    repo_url      = local.repo_url
    repo_ref      = var.repo_ref
    das_url       = local.das_url
    token         = each.value.token
    ipv6_supernet = each.value.ipv6_supernet
    wan_ip        = each.value.wan_ip
    wan_prefix    = split("/", local.wan_cidr)[1]
    wan_gw        = local.wan_gw
  }))
}

resource "cloudstack_nic" "orch_wan" {
  for_each           = local.orchs
  network_id         = cloudstack_network.wan.id
  virtual_machine_id = cloudstack_instance.orch[each.key].id
  ip_address         = each.value.wan_ip
}

# A public address on the mgmt network for each orchestration server: every port of
# it goes to the server. The firewall decides which ones are open.
resource "cloudstack_ipaddress" "orch_mgmt" {
  for_each   = local.orchs
  network_id = cloudstack_network.mgmt.id
  zone       = var.zone
  project    = local.project
}

resource "cloudstack_static_nat" "orch_mgmt" {
  for_each           = local.orchs
  ip_address_id      = cloudstack_ipaddress.orch_mgmt[each.key].id
  virtual_machine_id = cloudstack_instance.orch[each.key].id
  vm_guest_ip        = each.value.mgmt_ip
}

resource "cloudstack_firewall" "orch_mgmt" {
  for_each      = local.orchs
  ip_address_id = cloudstack_ipaddress.orch_mgmt[each.key].id
  managed       = true
  rule {
    cidr_list = var.admin_cidrs
    protocol  = "tcp"
    ports     = ["22", "80", "443"]
  }
  depends_on = [cloudstack_static_nat.orch_mgmt]
}

# And one on the wan network, for WireGuard. A VEP always calls port 51820, so the
# two servers cannot share one address.
resource "cloudstack_ipaddress" "orch_wan" {
  for_each   = local.orchs
  network_id = cloudstack_network.wan.id
  zone       = var.zone
  project    = local.project
}

resource "cloudstack_firewall" "orch_wan" {
  for_each      = local.orchs
  ip_address_id = cloudstack_ipaddress.orch_wan[each.key].id
  managed       = true
  rule {
    cidr_list = var.vep_cidrs
    protocol  = "udp"
    ports     = [tostring(local.wireguard_port)]
  }
}

# To the address on the wan network: that NIC is in the UNTRUST namespace, where
# WireGuard listens.
resource "cloudstack_port_forward" "orch_wan" {
  for_each      = local.orchs
  ip_address_id = cloudstack_ipaddress.orch_wan[each.key].id
  managed       = true
  forward {
    protocol           = "udp"
    private_port       = local.wireguard_port
    public_port        = local.wireguard_port
    virtual_machine_id = cloudstack_instance.orch[each.key].id
    vm_guest_ip        = cloudstack_nic.orch_wan[each.key].ip_address
  }
}

# ----- VEPs -----
resource "cloudstack_instance" "vep" {
  for_each         = local.veps
  name             = "vep-lab-${each.key}"
  service_offering = var.service_offering
  network_id       = cloudstack_network.mgmt.id
  template         = var.vep_template
  zone             = var.zone
  project          = local.project
  ip_address       = each.value.mgmt_ip
  root_disk_size   = 40
  expunge          = true

  user_data = base64encode(templatefile("${path.module}/cloud-init/vep.yaml.tftpl", {
    name        = each.key
    password    = var.lab_password
    dns         = local.dns
    ca_pem      = local.ca_pem
    repo_url    = local.repo_url
    repo_ref    = var.repo_ref
    vep_version = var.vep_version
    das_host    = local.das.ip
  }))
}

resource "cloudstack_nic" "vep_wan" {
  for_each           = local.veps
  network_id         = cloudstack_network.wan.id
  virtual_machine_id = cloudstack_instance.vep[each.key].id
  ip_address         = each.value.wan_ip
}
