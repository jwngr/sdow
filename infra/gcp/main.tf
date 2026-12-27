resource "google_service_account" "app" {
  project      = var.project_id
  account_id   = var.service_account_id
  display_name = "SDOW deployment ${var.service_account_id}"
}

resource "google_storage_bucket_iam_member" "artifacts" {
  bucket = var.artifact_bucket
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.app.email}"
}

locals {
  cutover_bucket   = var.cutover_bucket == "" ? var.backup_bucket : var.cutover_bucket
  cutover_acl_mode = var.cutover_acl_mode == "" ? var.backup_acl_mode : var.cutover_acl_mode
  startup = replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(replace(
    file("${path.module}/startup.sh"),
    "__OPS_CONFIG_BASE64__", filebase64("${path.module}/ops-agent-config.yaml")),
    "__OPS_SETUP_BASE64__", filebase64("${path.module}/install-ops-agent.sh")),
    "__OPS_REPO_BASE64__", filebase64("${path.module}/google-ops-agent-repo.sh")),
    "__DOWNLOAD_ARTIFACTS_BASE64__", filebase64("${path.module}/download_artifacts.py")),
    "__ARTIFACT_BUCKET__", var.artifact_bucket),
    "__ARTIFACT_PREFIX__", var.artifact_prefix),
    "__ARTIFACT_BILLING_PROJECT__", var.artifact_billing_project),
    "__APP_SHA256__", var.app_sha256),
    "__GRAPH_SHA256__", var.graph_sha256),
    "__METADATA_SHA256__", var.metadata_sha256),
    "__SDOW_OFFLINE__", var.offline ? "1" : "0"),
    "__ALLOW_EMPTY_HISTORY__", var.allow_empty_history ? "1" : "0"),
    "__SDOW_HOSTNAME__", var.hostname),
    "__BACKUP_BUCKET__", var.backup_bucket),
    "__BACKUP_BILLING_PROJECT__", var.backup_billing_project),
  "__BACKUP_ACL_MODE__", var.backup_acl_mode)
}

# The startup script cannot reconcile configuration after the initial install.
# Force a fresh VM whenever its boot-time configuration changes. A separate
# trigger per name ensures adding a candidate does not replace the active VM.
resource "terraform_data" "vm_configuration" {
  for_each = var.instance_names
  triggers_replace = sha256(jsonencode({
    startup               = local.startup
    project_id            = var.project_id
    zone                  = var.zone
    service_account_id    = var.service_account_id
    image                 = var.image
    machine_type          = var.machine_type
    disk_size_gb          = var.disk_size_gb
    boot_disk_auto_delete = var.boot_disk_auto_delete
    ssh_username          = var.ssh_username
    ssh_public_key        = var.ssh_public_key
    max_run_seconds       = var.max_run_seconds
    purpose_label         = var.purpose_label
    public_network_tags   = sort(var.public_network_tags)
  }))
}

resource "google_compute_instance" "app" {
  for_each     = var.instance_names
  project      = var.project_id
  zone         = var.zone
  name         = each.value
  machine_type = var.machine_type
  labels       = { purpose = var.purpose_label }
  tags         = var.public_network_tags

  boot_disk {
    auto_delete = var.boot_disk_auto_delete
    initialize_params {
      image = var.image
      size  = var.disk_size_gb
      type  = "pd-ssd"
    }
  }

  network_interface {
    network = "default"
    access_config {}
  }

  metadata = {
    "block-project-ssh-keys" = "TRUE"
    "ssh-keys"               = "${var.ssh_username}:${var.ssh_public_key}"
    "startup-script"         = local.startup
  }

  service_account {
    email  = google_service_account.app.email
    scopes = [var.backup_bucket == "" ? "https://www.googleapis.com/auth/devstorage.read_only" : "https://www.googleapis.com/auth/devstorage.read_write", "https://www.googleapis.com/auth/logging.write", "https://www.googleapis.com/auth/monitoring.write"]
  }

  scheduling {
    automatic_restart           = true
    on_host_maintenance         = "MIGRATE"
    instance_termination_action = var.max_run_seconds > 0 ? "DELETE" : null
    dynamic "max_run_duration" {
      for_each = var.max_run_seconds > 0 ? [var.max_run_seconds] : []
      content { seconds = max_run_duration.value }
    }
  }

  lifecycle {
    replace_triggered_by = [terraform_data.vm_configuration[each.key]]
    precondition {
      condition     = var.allow_empty_history || var.backup_bucket != ""
      error_message = "A backup bucket is required unless this is a disposable empty-history test."
    }
  }

  depends_on = [
    google_storage_bucket_iam_member.artifacts,
    google_storage_bucket_iam_member.backup_writer,
    google_storage_bucket_iam_member.cutover_reader,
    google_project_iam_member.billing,
    google_project_iam_member.log_writer,
    google_project_iam_member.metric_writer,
  ]
}

output "instances" {
  value = { for name, vm in google_compute_instance.app : name => {
    external_ip = vm.network_interface[0].access_config[0].nat_ip
    internal_ip = vm.network_interface[0].network_ip
  } }
}

# Adding these IAM bindings does not change or replace the bucket. The condition
# limits object creation to backup names; requester-pays needs service usage.
resource "google_storage_bucket_iam_member" "backup_writer" {
  count  = var.backup_bucket == "" ? 0 : 1
  bucket = var.backup_bucket
  role   = "roles/storage.objectCreator"
  member = "serviceAccount:${google_service_account.app.email}"
  # IAM conditions require uniform bucket access. Fine-grained object ACLs
  # can grant additional access beyond the objectCreator role.
  dynamic "condition" {
    for_each = var.backup_acl_mode == "uniform" ? [1] : []
    content {
      title       = "sdow-history-backups"
      description = "Write only under the history backup prefix"
      expression  = "resource.name.startsWith('projects/_/buckets/${var.backup_bucket}/objects/backups/')"
    }
  }
}

# Inspect the bucket with the operator's credentials before granting read access.
data "google_storage_bucket" "cutover" {
  count = local.cutover_bucket != "" && var.cutover_read_access ? 1 : 0
  name  = local.cutover_bucket
}

# Fine-grained buckets cannot use IAM conditions, so this grant covers the bucket.
resource "google_storage_bucket_iam_member" "cutover_reader" {
  count  = local.cutover_bucket != "" && var.cutover_read_access ? 1 : 0
  bucket = local.cutover_bucket
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.app.email}"
  dynamic "condition" {
    for_each = local.cutover_acl_mode == "uniform" ? [1] : []
    content {
      title       = "sdow-cutover-reader"
      description = "Read history transfer objects during cutover"
      expression  = "resource.name == 'projects/_/buckets/${local.cutover_bucket}' || resource.name.startsWith('projects/_/buckets/${local.cutover_bucket}/objects/cutovers/')"
    }
  }
  lifecycle {
    precondition {
      condition     = data.google_storage_bucket.cutover[0].uniform_bucket_level_access == (local.cutover_acl_mode == "uniform")
      error_message = "The cutover bucket access mode must match cutover_acl_mode (or backup_acl_mode when unset)."
    }
    precondition {
      condition     = data.google_storage_bucket.cutover[0].public_access_prevention == "enforced"
      error_message = "The cutover bucket must explicitly enforce public access prevention."
    }
  }
}

# The transfer helper reads bucket metadata before uploading private history.
resource "google_storage_bucket_iam_member" "cutover_metadata" {
  count  = local.cutover_bucket != "" && var.cutover_read_access ? 1 : 0
  bucket = local.cutover_bucket
  role   = "roles/storage.legacyBucketReader"
  member = "serviceAccount:${google_service_account.app.email}"
  lifecycle {
    precondition {
      condition     = data.google_storage_bucket.cutover[0].public_access_prevention == "enforced"
      error_message = "The cutover bucket must explicitly enforce public access prevention."
    }
  }
}

resource "google_storage_bucket_iam_member" "cutover_writer" {
  count  = local.cutover_bucket != "" && var.cutover_read_access && (local.cutover_acl_mode == "uniform" || local.cutover_bucket != var.backup_bucket) ? 1 : 0
  bucket = local.cutover_bucket
  role   = "roles/storage.objectCreator"
  member = "serviceAccount:${google_service_account.app.email}"
  dynamic "condition" {
    for_each = local.cutover_acl_mode == "uniform" ? [1] : []
    content {
      title       = "sdow-cutover-writer"
      description = "Create history transfer objects during cutover"
      expression  = "resource.name.startsWith('projects/_/buckets/${local.cutover_bucket}/objects/cutovers/')"
    }
  }
  lifecycle {
    precondition {
      condition     = data.google_storage_bucket.cutover[0].uniform_bucket_level_access == (local.cutover_acl_mode == "uniform")
      error_message = "The cutover bucket access mode must match cutover_acl_mode (or backup_acl_mode when unset)."
    }
    precondition {
      condition     = data.google_storage_bucket.cutover[0].public_access_prevention == "enforced"
      error_message = "The cutover bucket must explicitly enforce public access prevention."
    }
  }
}

resource "google_project_iam_member" "billing" {
  for_each = toset(compact([var.artifact_billing_project, var.backup_bucket != "" ? var.backup_billing_project : ""]))
  project  = each.value
  role     = "roles/serviceusage.serviceUsageConsumer"
  member   = "serviceAccount:${google_service_account.app.email}"
}

resource "google_project_iam_member" "log_writer" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.app.email}"
}

# The Ops Agent needs permission to write host metrics for this deployment.
resource "google_project_iam_member" "metric_writer" {
  project = var.project_id
  role    = "roles/monitoring.metricWriter"
  member  = "serviceAccount:${google_service_account.app.email}"
}

# Reuse the existing uptime check/channel. The policy is opt-in and defaults off.
resource "google_monitoring_alert_policy" "uptime" {
  count                 = var.uptime_alert_check_id == "" ? 0 : 1
  project               = var.project_id
  display_name          = "SDOW API uptime"
  combiner              = "OR"
  enabled               = var.uptime_alert_enabled
  notification_channels = var.uptime_alert_notification_channels
  conditions {
    display_name = "SDOW HTTPS uptime check failed"
    condition_threshold {
      filter          = "metric.type=\"monitoring.googleapis.com/uptime_check/check_passed\" AND resource.type=\"uptime_url\" AND metric.label.\"check_id\"=\"${var.uptime_alert_check_id}\""
      comparison      = "COMPARISON_LT"
      threshold_value = 1
      duration        = "300s"
      aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_NEXT_OLDER"
        cross_series_reducer = "REDUCE_COUNT_TRUE"
        group_by_fields      = ["resource.label.project_id", "resource.label.host"]
      }
      trigger { count = 1 }
    }
  }
}
