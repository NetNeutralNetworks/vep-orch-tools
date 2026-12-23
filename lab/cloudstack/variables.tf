# ----- CloudStack -----
variable "api_url" {
  type        = string
  description = "CloudStack API URL, like https://cloudstack.example/client/api"
}
variable "api_key" {
  type      = string
  sensitive = true
}
variable "secret_key" {
  type      = string
  sensitive = true
}
variable "project" {
  type        = string
  description = "The CloudStack project every VM and network goes into. It must exist, unless create_project is set."
  default     = "vep-lab"
}
variable "create_project" {
  type        = bool
  description = "Make the project here instead of using one that exists. The API key must be allowed to (allow.user.create.projects), and terraform destroy then removes the project too."
  default     = false
}
variable "zone" {
  type    = string
  default = "DC0002"
}
variable "network_offering" {
  type    = string
  default = "DefaultIsolatedNetworkOfferingWithSourceNatService"
}
variable "service_offering" {
  type    = string
  default = "M Instance"
}
variable "server_template" {
  type        = string
  description = "Template for the DAS host and the orchestration servers"
  default     = "Ubuntu Server 24.04 LTS"
}
variable "vep_template" {
  type        = string
  description = "Template for the VEPs. The VEP software is made for Ubuntu 22.04."
  default     = "Ubuntu Server 22.04 LTS"
}
variable "admin_cidrs" {
  type        = list(string)
  description = "Who may reach the forwarded SSH ports"
  default     = ["10.0.0.0/8", "192.168.0.0/16"]
}
variable "vep_cidrs" {
  type        = list(string)
  description = "Who may reach WireGuard (udp 51820) on the public address of each orchestration server"
  default     = ["0.0.0.0/0"]
}
variable "dns_servers" {
  type        = list(string)
  description = "DNS servers set on every VM. Empty: the ones CloudStack hands out (its virtual router)."
  default     = []
}

# ----- The lab -----
variable "lab_password" {
  type        = string
  description = "Password of nc-admin on every VM (also the console's device login)"
  sensitive   = true
}
variable "github_pat" {
  type        = string
  description = "GitHub token that may read vep-orch-tools; empty if the repo is public"
  default     = ""
  sensitive   = true
}
variable "repo_ref" {
  type        = string
  description = "Branch or tag of vep-orch-tools to install from"
  default     = "feature/fleet-console"
}
variable "vep_version" {
  type        = string
  description = "The update package (opt/ncubed/updates/<version>) installed on the VEPs"
  default     = "20260129-0000"
}
variable "orch_tokens" {
  type        = list(string)
  description = "The token each orchestration server shows the DAS, in order (orch-1, orch-2)"
  default     = ["", ""]
  sensitive   = true
}
