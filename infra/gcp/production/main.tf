terraform {
  required_version = ">= 1.5.0"
  required_providers { google = { source = "hashicorp/google", version = "~> 8.12" } }
  backend "gcs" {
    bucket = "sdow-prod-tfstate-1e99c77d"
    prefix = "deployments/20261226-01"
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
variable "candidate_private" {
  type    = bool
  default = false
}
module "api" {
  source                = "../"
  project_id            = "sdow-prod"
  zone                  = "us-central1-c"
  artifact_bucket       = "sdow-prod-deployments"
  artifact_prefix       = "20261201/20261226-01"
  backup_bucket         = "sdow-prod-search-backups"
  backup_acl_mode       = "uniform"
  cutover_read_access   = var.cutover_read_access
  cutover_bucket        = var.cutover_bucket
  cutover_acl_mode      = var.cutover_acl_mode
  service_account_id    = "sdow-prod-api-20261226-01"
  instance_names        = ["sdow-prod-api-20261226-01"]
  ssh_public_key        = var.ssh_public_key
  app_sha256            = "e72f0ae6421ab1f7fb3e2db49135828a5f9677125481b6becc3724ed90e55079"
  graph_sha256          = "80676e27c15684d52cdb173654b2c15d8cb29780046f2bb759cc99c7c98cbffd"
  metadata_sha256       = "fa0baff29ebe2cab1d881ce284710d3000ad6169befa9aabc23dee2c9d300cb9"
  machine_type          = "e2-micro"
  disk_size_gb          = 32
  boot_disk_auto_delete = false
  public_network_tags   = ["http-server", "https-server"]
}
resource "google_compute_firewall" "iap_ssh" {
  name                    = "sdow-prod-api-20261226-01-iap-ssh"
  network                 = "default"
  direction               = "INGRESS"
  priority                = 800
  source_ranges           = ["35.235.240.0/20"]
  target_service_accounts = ["sdow-prod-api-20261226-01@sdow-prod.iam.gserviceaccount.com"]
  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
  depends_on = [module.api]
}
resource "google_compute_firewall" "candidate_gate" {
  name                    = "sdow-prod-api-20261226-01-candidate-gate"
  network                 = "default"
  direction               = "INGRESS"
  priority                = 700
  source_ranges           = ["0.0.0.0/0"]
  target_service_accounts = ["sdow-prod-api-20261226-01@sdow-prod.iam.gserviceaccount.com"]
  disabled                = !var.candidate_private
  deny {
    protocol = "tcp"
    ports    = ["80", "443"]
  }
  depends_on = [module.api]
}
resource "google_compute_firewall" "ssh_deny" {
  name                    = "sdow-prod-api-20261226-01-ssh-deny"
  network                 = "default"
  direction               = "INGRESS"
  priority                = 900
  source_ranges           = ["0.0.0.0/0"]
  target_service_accounts = ["sdow-prod-api-20261226-01@sdow-prod.iam.gserviceaccount.com"]
  deny {
    protocol = "tcp"
    ports    = ["22"]
  }
  depends_on = [module.api]
}
output "instances" { value = module.api.instances }
