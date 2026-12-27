# All Google resources are mocked; this never contacts or modifies GCP.
mock_provider "google" {
  mock_data "google_storage_bucket" {
    defaults = { uniform_bucket_level_access = false, public_access_prevention = "enforced" }
  }
}

variables {
  project_id          = "sdow-test"
  zone                = "us-central1-c"
  artifact_bucket     = "sdow-test-artifacts"
  backup_bucket       = "sdow-test-backups"
  service_account_id  = "sdow-test"
  instance_names      = ["candidate"]
  ssh_public_key      = "ssh-ed25519 AAAA-test"
  app_sha256          = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  graph_sha256        = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  metadata_sha256     = "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
  allow_empty_history = true
}

run "without_cutover_access" {
  command = apply
  assert {
    condition     = length(google_storage_bucket_iam_member.cutover_reader) == 0
    error_message = "Cutover read access must be disabled by default."
  }
  assert {
    condition     = google_project_iam_member.metric_writer.role == "roles/monitoring.metricWriter"
    error_message = "The VM identity needs the Monitoring metric writer role."
  }
  assert {
    condition     = contains(google_compute_instance.app["candidate"].service_account[0].scopes, "https://www.googleapis.com/auth/monitoring.write")
    error_message = "The VM needs the Monitoring write access scope."
  }
}

run "grant_cutover_access" {
  command = plan
  variables { cutover_read_access = true }
}

run "with_cutover_access" {
  command = apply
  variables { cutover_read_access = true }
  assert {
    condition     = length(google_storage_bucket_iam_member.cutover_reader) == 1
    error_message = "Cutover read access must be present when enabled."
  }
}

run "revoke_cutover_access" {
  command = plan
}

run "uniform_bucket_allowed_for_backups" {
  command = plan
  variables { backup_acl_mode = "uniform" }
  assert {
    condition     = length(google_storage_bucket_iam_member.cutover_reader) == 0
    error_message = "Uniform buckets remain available for backups without cutover access."
  }
}

run "uniform_bucket_allowed_for_cutover" {
  command = plan
  variables {
    backup_acl_mode     = "uniform"
    cutover_read_access = true
  }
  override_data {
    target = data.google_storage_bucket.cutover[0]
    values = { uniform_bucket_level_access = true, public_access_prevention = "enforced" }
  }
  assert {
    condition     = length(google_storage_bucket_iam_member.cutover_writer) == 1
    error_message = "Uniform cutover requires temporary write permission."
  }
}

run "mismatched_bucket_mode_rejected_for_cutover" {
  command = plan
  variables { cutover_read_access = true }
  override_data {
    target = data.google_storage_bucket.cutover[0]
    values = { uniform_bucket_level_access = true, public_access_prevention = "enforced" }
  }
  expect_failures = [google_storage_bucket_iam_member.cutover_reader]
}

run "uniform_base" {
  command = apply
  variables { backup_acl_mode = "uniform" }
}

run "uniform_grant_cutover_access" {
  command = plan
  variables {
    backup_acl_mode     = "uniform"
    cutover_read_access = true
  }
  override_data {
    target = data.google_storage_bucket.cutover[0]
    values = { uniform_bucket_level_access = true, public_access_prevention = "enforced" }
  }
}

run "public_transfer_bucket_rejected" {
  command = plan
  variables {
    backup_acl_mode     = "uniform"
    cutover_read_access = true
  }
  override_data {
    target = data.google_storage_bucket.cutover[0]
    values = { uniform_bucket_level_access = true, public_access_prevention = "inherited" }
  }
  expect_failures = [google_storage_bucket_iam_member.cutover_reader, google_storage_bucket_iam_member.cutover_metadata, google_storage_bucket_iam_member.cutover_writer]
}

run "shared_transfer_bucket" {
  command = plan
  variables {
    backup_acl_mode     = "uniform"
    cutover_bucket      = "sdow-shared-transfer"
    cutover_acl_mode    = "uniform"
    cutover_read_access = true
  }
  override_data {
    target = data.google_storage_bucket.cutover[0]
    values = { uniform_bucket_level_access = true, public_access_prevention = "enforced" }
  }
  assert {
    condition     = google_storage_bucket_iam_member.cutover_reader[0].bucket == "sdow-shared-transfer" && google_storage_bucket_iam_member.cutover_writer[0].bucket == "sdow-shared-transfer"
    error_message = "Both cutover grants must target the shared transfer bucket."
  }
  assert {
    condition     = google_storage_bucket_iam_member.cutover_writer[0].condition[0].expression == "resource.name.startsWith('projects/_/buckets/sdow-shared-transfer/objects/cutovers/')"
    error_message = "Cutover writes must be scoped to the shared bucket's cutovers prefix."
  }
  assert {
    condition     = google_storage_bucket_iam_member.cutover_reader[0].condition[0].expression == "resource.name == 'projects/_/buckets/sdow-shared-transfer' || resource.name.startsWith('projects/_/buckets/sdow-shared-transfer/objects/cutovers/')"
    error_message = "Uniform cutover reads must be scoped to the transfer prefix while allowing bucket listing."
  }
}

run "separate_fine_grained_transfer_bucket" {
  command = plan
  variables {
    backup_acl_mode     = "uniform"
    cutover_bucket      = "sdow-shared-transfer"
    cutover_acl_mode    = "private"
    cutover_read_access = true
  }
  assert {
    condition     = google_storage_bucket_iam_member.cutover_writer[0].bucket == "sdow-shared-transfer" && length(google_storage_bucket_iam_member.cutover_writer[0].condition) == 0
    error_message = "A separate fine-grained transfer bucket needs temporary bucket-wide create access."
  }
}
