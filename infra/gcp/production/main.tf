terraform {
  required_version = ">= 1.5.0"
  required_providers { google = { source = "hashicorp/google", version = "~> 8.12" } }
  backend "gcs" {
    bucket = "sdow-prod-tfstate-1e99c77d"
    prefix = "candidates/sdow-rust-replacement-20261225"
  }
}
provider "google" { project = "sdow-prod" }

variable "ssh_public_key" {
  type = string
}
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
resource "google_storage_bucket" "artifacts" {
  name                        = "sdow-prod-artifacts-replacement-20261225"
  location                    = "US-CENTRAL1"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  lifecycle { prevent_destroy = true }
}
resource "google_compute_firewall" "iap_ssh" {
  name          = "sdow-replacement-20261225-iap-ssh"
  network       = "default"
  direction     = "INGRESS"
  priority      = 800
  source_ranges = ["35.235.240.0/20"]
  target_tags   = ["sdow-replacement-20261225"]
  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
}
module "candidate" {
  source                 = "../"
  project_id             = "sdow-prod"
  zone                   = "us-central1-c"
  artifact_bucket        = google_storage_bucket.artifacts.name
  backup_bucket          = "sdow-prod"
  cutover_read_access    = var.cutover_read_access
  cutover_bucket         = var.cutover_bucket
  cutover_acl_mode       = var.cutover_acl_mode
  backup_billing_project = "sdow-prod"
  backup_acl_mode        = "private"
  service_account_id     = "sdow-replace-20261225"
  instance_names         = []
  ssh_public_key         = var.ssh_public_key
  app_sha256             = "feeb06f2e7258724baa3e26772d732b8f2dda8b4e94d3e5759e4bc5b185ccd65"
  graph_sha256           = "80676e27c15684d52cdb173654b2c15d8cb29780046f2bb759cc99c7c98cbffd"
  metadata_sha256        = "fa0baff29ebe2cab1d881ce284710d3000ad6169befa9aabc23dee2c9d300cb9"
  boot_disk_auto_delete  = false
  public_network_tags    = ["http-server", "https-server", "sdow-replacement-20261225"]
  depends_on             = [google_compute_firewall.iap_ssh]
}
