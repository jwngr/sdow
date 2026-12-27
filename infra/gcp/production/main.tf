terraform {
  required_version = ">= 1.5.0"
  required_providers { google = { source = "hashicorp/google", version = "~> 8.12" } }
  backend "gcs" {
    bucket = "sdow-prod-tfstate-1e99c77d"
    # Keep the promoted deployment's existing prefix. Use init -reconfigure
    # so the previous deployment's state stays separate.
    prefix = "candidates/sdow-prod-api-20261227-02"
  }
}

locals {
  project_id    = "sdow-prod"
  deployment_id = "20261227-02"
  vm_name       = "sdow-prod-api-${local.deployment_id}"
  vm_account    = "${local.vm_name}@${local.project_id}.iam.gserviceaccount.com"
}

provider "google" { project = local.project_id }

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

# Keep the resource addresses from the candidate state after promotion.
resource "google_storage_bucket" "candidate_backups" {
  name                        = "sdow-prod-backups-${local.deployment_id}"
  location                    = "US"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  soft_delete_policy { retention_duration_seconds = 604800 }
  lifecycle_rule {
    action { type = "Delete" }
    condition {
      age            = 30
      matches_prefix = ["backups/", "cutovers/"]
    }
  }
  lifecycle { prevent_destroy = true }
}

module "sdow" {
  source              = "../"
  project_id          = local.project_id
  zone                = "us-central1-c"
  artifact_bucket     = "sdow-prod-deployments"
  artifact_prefix     = "20261201/${local.deployment_id}"
  backup_bucket       = google_storage_bucket.candidate_backups.name
  backup_acl_mode     = "uniform"
  cutover_read_access = var.cutover_read_access
  cutover_bucket      = var.cutover_bucket
  cutover_acl_mode    = var.cutover_acl_mode
  service_account_id  = local.vm_name
  instance_names      = [local.vm_name]
  ssh_public_key      = var.ssh_public_key
  app_sha256          = "161e89c451c81bc03e5b3b08d3050a8466c0f6859ab6ed64c4eb0a6607a07f32"
  graph_sha256        = "80676e27c15684d52cdb173654b2c15d8cb29780046f2bb759cc99c7c98cbffd"
  metadata_sha256     = "fa0baff29ebe2cab1d881ce284710d3000ad6169befa9aabc23dee2c9d300cb9"
  public_network_tags = []

  # Preserve the serving VM's bootstrap digest until a candidate with the
  # matching nginx search limits is promoted. Remove this pin at promotion.
  gunicorn_threads = 2
}

# Lower priority numbers win. Only IAP SSH and public web traffic can pass
# the catch-all deny rule for this VM's dedicated service account.
resource "google_compute_firewall" "iap_ssh" {
  name                    = "${local.vm_name}-iap-ssh"
  network                 = "default"
  direction               = "INGRESS"
  priority                = 800
  source_ranges           = ["35.235.240.0/20"]
  target_service_accounts = [local.vm_account]
  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
  depends_on = [module.sdow]
}

resource "google_compute_firewall" "promoted_web" {
  name                    = "${local.vm_name}-public-web"
  network                 = "default"
  direction               = "INGRESS"
  priority                = 850
  source_ranges           = ["0.0.0.0/0"]
  target_service_accounts = [local.vm_account]
  allow {
    protocol = "tcp"
    ports    = ["80", "443"]
  }
  depends_on = [module.sdow]
}

resource "google_compute_firewall" "candidate_isolation" {
  name                    = "${local.vm_name}-isolation"
  network                 = "default"
  direction               = "INGRESS"
  priority                = 900
  source_ranges           = ["0.0.0.0/0"]
  target_service_accounts = [local.vm_account]
  deny { protocol = "all" }
  depends_on = [module.sdow]
}

output "instances" { value = module.sdow.instances }
