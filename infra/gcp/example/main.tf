terraform {
  required_version = ">= 1.5.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
  # Set bucket and prefix with -backend-config during init; use a private bucket.
  backend "gcs" {}
}

provider "google" { project = var.project_id }

variable "project_id" { type = string }
variable "zone" { type = string }
variable "artifact_bucket" { type = string }
variable "artifact_prefix" {
  type    = string
  default = ""
}
variable "backup_bucket" { type = string }
variable "backup_acl_mode" {
  type    = string
  default = "uniform"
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
variable "service_account_id" { type = string }
variable "instance_names" { type = set(string) }
variable "ssh_public_key" { type = string }
variable "app_sha256" { type = string }
variable "graph_sha256" { type = string }
variable "metadata_sha256" { type = string }
variable "hostname" { type = string }
variable "public_network_tags" { type = list(string) }
variable "backup_billing_project" { type = string }
variable "uptime_alert_check_id" {
  type    = string
  default = ""
}
variable "uptime_alert_notification_channels" {
  type    = list(string)
  default = []
}
variable "uptime_alert_enabled" {
  type    = bool
  default = false
}
variable "artifact_billing_project" {
  type    = string
  default = ""
}

module "sdow" {
  source                             = "../"
  project_id                         = var.project_id
  zone                               = var.zone
  artifact_bucket                    = var.artifact_bucket
  artifact_prefix                    = var.artifact_prefix
  artifact_billing_project           = var.artifact_billing_project
  backup_bucket                      = var.backup_bucket
  cutover_read_access                = var.cutover_read_access
  cutover_bucket                     = var.cutover_bucket
  cutover_acl_mode                   = var.cutover_acl_mode
  backup_billing_project             = var.backup_billing_project
  service_account_id                 = var.service_account_id
  instance_names                     = var.instance_names
  ssh_public_key                     = var.ssh_public_key
  app_sha256                         = var.app_sha256
  graph_sha256                       = var.graph_sha256
  metadata_sha256                    = var.metadata_sha256
  hostname                           = var.hostname
  public_network_tags                = var.public_network_tags
  backup_acl_mode                    = var.backup_acl_mode
  uptime_alert_check_id              = var.uptime_alert_check_id
  uptime_alert_notification_channels = var.uptime_alert_notification_channels
  uptime_alert_enabled               = var.uptime_alert_enabled
}

resource "google_compute_firewall" "iap_ssh" {
  name                    = "${var.service_account_id}-iap-ssh"
  network                 = "default"
  direction               = "INGRESS"
  priority                = 800
  source_ranges           = ["35.235.240.0/20"]
  target_service_accounts = ["${var.service_account_id}@${var.project_id}.iam.gserviceaccount.com"]
  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
  depends_on = [module.sdow]
}

output "instances" { value = module.sdow.instances }
