terraform {
  required_version = ">= 1.5.0"
  required_providers { google = { source = "hashicorp/google", version = "~> 8.12" } }
  backend "gcs" {
    bucket = "sdow-prod-tfstate-1e99c77d"
    prefix = "storage/migration"
  }
}

provider "google" { project = "sdow-prod" }

variable "enable_backup_lifecycle" {
  description = "Enable the 30-day lifecycle for backups and cutover files."
  type        = bool
  default     = true
}


resource "google_storage_bucket" "datasets" {
  name                        = "sdow-prod-datasets"
  location                    = "US-CENTRAL1"
  uniform_bucket_level_access = true
  requester_pays              = true
  storage_class               = "STANDARD"
  lifecycle_rule {
    action {
      type          = "SetStorageClass"
      storage_class = "COLDLINE"
    }
    condition {
      matches_prefix        = ["archive/"]
      matches_storage_class = ["STANDARD"]
    }
  }
  lifecycle { prevent_destroy = true }
}

resource "google_storage_bucket_iam_member" "datasets_public" {
  bucket = google_storage_bucket.datasets.name
  role   = "roles/storage.objectViewer"
  member = "allUsers"
}

resource "google_storage_bucket" "backups" {
  name                        = "sdow-prod-search-backups"
  location                    = "US"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  soft_delete_policy { retention_duration_seconds = 604800 }
  dynamic "lifecycle_rule" {
    for_each = var.enable_backup_lifecycle ? [1] : []
    content {
      action { type = "Delete" }
      condition {
        age            = 30
        matches_prefix = ["backups/", "cutovers/"]
      }
    }
  }
  lifecycle { prevent_destroy = true }
}

resource "google_storage_bucket" "deployments" {
  name                        = "sdow-prod-deployments"
  location                    = "US-CENTRAL1"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  lifecycle { prevent_destroy = true }
}
