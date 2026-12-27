variable "project_id" {
  type = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.project_id))
    error_message = "project_id must be a valid GCP project ID"
  }
}
variable "zone" { type = string }
variable "artifact_bucket" {
  type = string
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9._-]*[a-z0-9]$", var.artifact_bucket))
    error_message = "artifact_bucket must be a valid bucket name"
  }
}
variable "artifact_prefix" {
  type    = string
  default = ""
  validation {
    condition     = var.artifact_prefix == "" || can(regex("^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*$", var.artifact_prefix))
    error_message = "artifact_prefix must contain safe path components"
  }
}
variable "service_account_id" { type = string }
variable "instance_names" { type = set(string) }
variable "ssh_public_key" { type = string }
variable "app_sha256" {
  type = string
  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.app_sha256))
    error_message = "app_sha256 must be a lowercase SHA-256 digest"
  }
}
variable "graph_sha256" {
  type = string
  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.graph_sha256))
    error_message = "graph_sha256 must be a lowercase SHA-256 digest"
  }
}
variable "metadata_sha256" {
  type = string
  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.metadata_sha256))
    error_message = "metadata_sha256 must be a lowercase SHA-256 digest"
  }
}
variable "image" {
  type    = string
  default = "projects/debian-cloud/global/images/debian-13-trixie-v20261215"
}
variable "machine_type" {
  type    = string
  default = "e2-micro"
}
variable "disk_size_gb" {
  type    = number
  default = 32
  validation {
    condition     = var.disk_size_gb >= 10 && floor(var.disk_size_gb) == var.disk_size_gb
    error_message = "disk_size_gb must be a whole number of at least 10 GiB"
  }
}
variable "max_run_seconds" {
  type    = number
  default = 0
  validation {
    condition     = var.max_run_seconds >= 0 && floor(var.max_run_seconds) == var.max_run_seconds
    error_message = "max_run_seconds must be a nonnegative whole number of seconds"
  }
}
variable "ssh_username" {
  type    = string
  default = "sdowadmin"
}
# Leave a thread available for health checks above nginx's search limit.
# More worker processes would also create additional Rust worker pools.
variable "gunicorn_threads" {
  type    = number
  default = 3
  validation {
    condition     = var.gunicorn_threads > 0 && floor(var.gunicorn_threads) == var.gunicorn_threads
    error_message = "gunicorn_threads must be a positive integer"
  }
}
variable "offline" {
  type    = bool
  default = false
}
variable "boot_disk_auto_delete" {
  type    = bool
  default = false
}
variable "purpose_label" {
  type    = string
  default = "sdow-service"
}
variable "allow_empty_history" {
  type    = bool
  default = false
}
variable "hostname" {
  type    = string
  default = "api.sixdegreesofwikipedia.com"
  validation {
    condition     = can(regex("^[A-Za-z0-9.-]+$", var.hostname))
    error_message = "hostname must contain only DNS characters"
  }
}
variable "backup_bucket" {
  type    = string
  default = ""
  validation {
    condition     = var.backup_bucket == "" || can(regex("^[a-z0-9][a-z0-9._-]*[a-z0-9]$", var.backup_bucket))
    error_message = "backup_bucket must be empty or a valid bucket name"
  }
}

variable "cutover_read_access" {
  description = "Allow this VM's service account to read cutover snapshots during a transfer."
  type        = bool
  default     = false
}
variable "cutover_bucket" {
  description = "Shared transfer bucket. Empty uses the VM's backup bucket."
  type        = string
  default     = ""
  validation {
    condition     = var.cutover_bucket == "" || can(regex("^[a-z0-9][a-z0-9._-]*[a-z0-9]$", var.cutover_bucket))
    error_message = "cutover_bucket must be empty or a valid bucket name"
  }
}
variable "cutover_acl_mode" {
  description = "Transfer bucket access mode. Empty uses backup_acl_mode."
  type        = string
  default     = ""
  validation {
    condition     = contains(["", "private", "uniform"], var.cutover_acl_mode)
    error_message = "cutover_acl_mode must be empty, private, or uniform"
  }
}
variable "backup_acl_mode" {
  type    = string
  default = "private"
  validation {
    condition     = contains(["private", "uniform"], var.backup_acl_mode)
    error_message = "backup_acl_mode must be private or uniform"
  }
}
variable "backup_billing_project" {
  type    = string
  default = ""
  validation {
    condition     = var.backup_billing_project == "" || can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.backup_billing_project))
    error_message = "backup_billing_project must be empty or a valid GCP project ID"
  }
}
variable "public_network_tags" {
  type    = list(string)
  default = []
}
variable "uptime_alert_check_id" {
  type    = string
  default = ""
  validation {
    condition     = var.uptime_alert_check_id == "" || can(regex("^[A-Za-z0-9_-]+$", var.uptime_alert_check_id))
    error_message = "uptime_alert_check_id must be empty or an uptime check ID"
  }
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
  validation {
    condition     = var.artifact_billing_project == "" || can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.artifact_billing_project))
    error_message = "artifact_billing_project must be empty or a valid GCP project ID"
  }
}
