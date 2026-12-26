# Retained for rollback and retirement of the previous VM. Do not apply this
# root as-is: the stopped VM and detached production IP intentionally differ
# from the configuration. Review any retirement plan before applying it.
terraform {
  required_version = ">= 1.5.0"
  required_providers { google = { source = "hashicorp/google", version = "~> 8.12" } }
  backend "gcs" {
    bucket = "sdow-prod-tfstate-1e99c77d"
    prefix = "candidates/storage-migration-20261226"
  }
}
provider "google" { project = "sdow-prod" }
variable "ssh_public_key" { type = string }
variable "cutover_read_access" {
  type    = bool
  default = false
}
variable "cutover_bucket" {
  type    = string
  default = ""
}
variable "cutover_acl_mode" {
  type    = string
  default = ""
}
resource "google_compute_firewall" "iap_ssh" {
  name                    = "sdow-migrate-20261226-iap-ssh"
  network                 = "default"
  direction               = "INGRESS"
  priority                = 800
  source_ranges           = ["35.235.240.0/20"]
  target_service_accounts = ["sdow-migrate-20261226@sdow-prod.iam.gserviceaccount.com"]
  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
}
moved {
  from = module.candidate
  to   = module.api
}

module "api" {
  source                = "../"
  project_id            = "sdow-prod"
  zone                  = "us-central1-c"
  artifact_bucket       = "sdow-prod-deployments"
  artifact_prefix       = "20261201/migration-20261226"
  backup_bucket         = "sdow-prod-search-backups"
  backup_acl_mode       = "uniform"
  cutover_read_access   = var.cutover_read_access
  cutover_bucket        = var.cutover_bucket
  cutover_acl_mode      = var.cutover_acl_mode
  service_account_id    = "sdow-migrate-20261226"
  instance_names        = ["sdow-migrate-20261226"]
  ssh_public_key        = var.ssh_public_key
  app_sha256            = "feeb06f2e7258724baa3e26772d732b8f2dda8b4e94d3e5759e4bc5b185ccd65"
  graph_sha256          = "80676e27c15684d52cdb173654b2c15d8cb29780046f2bb759cc99c7c98cbffd"
  metadata_sha256       = "fa0baff29ebe2cab1d881ce284710d3000ad6169befa9aabc23dee2c9d300cb9"
  machine_type          = "e2-micro"
  disk_size_gb          = 32
  boot_disk_auto_delete = false
  public_network_tags   = ["http-server", "https-server", "sdow-replacement-20261225"]
}
output "instances" { value = module.api.instances }
