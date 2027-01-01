# All Google resources are mocked; this never contacts or modifies GCP.
mock_provider "google" {
  mock_data "google_storage_bucket" {
    defaults = { uniform_bucket_level_access = true, public_access_prevention = "enforced" }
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
    condition     = google_storage_bucket_iam_member.backup_writer[0].condition[0].expression == "resource.name.startsWith('projects/_/buckets/sdow-test-backups/objects/backups/')"
    error_message = "Backup writes must be scoped to the backups prefix."
  }
}

run "grant_cutover_access" {
  command = plan
  assert {
    condition     = length(data.google_storage_bucket.history) == 1
    error_message = "Shared backup and transfer access should validate the bucket once."
  }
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

run "fine_grained_backup_rejected" {
  command = plan
  override_data {
    target = data.google_storage_bucket.history["sdow-test-backups"]
    values = { uniform_bucket_level_access = false, public_access_prevention = "enforced" }
  }
  expect_failures = [data.google_storage_bucket.history["sdow-test-backups"]]
}

run "public_backup_rejected" {
  command = plan
  override_data {
    target = data.google_storage_bucket.history["sdow-test-backups"]
    values = { uniform_bucket_level_access = true, public_access_prevention = "inherited" }
  }
  expect_failures = [data.google_storage_bucket.history["sdow-test-backups"]]
}

run "fine_grained_bucket_rejected_for_cutover" {
  command = plan
  variables {
    cutover_read_access = true
    cutover_bucket      = "sdow-shared-transfer"
  }
  override_data {
    target = data.google_storage_bucket.history["sdow-shared-transfer"]
    values = { uniform_bucket_level_access = false, public_access_prevention = "enforced" }
  }
  expect_failures = [data.google_storage_bucket.history["sdow-shared-transfer"]]
}

run "public_transfer_bucket_rejected" {
  command = plan
  variables {
    cutover_read_access = true
    cutover_bucket      = "sdow-shared-transfer"
  }
  override_data {
    target = data.google_storage_bucket.history["sdow-shared-transfer"]
    values = { uniform_bucket_level_access = true, public_access_prevention = "inherited" }
  }
  expect_failures = [data.google_storage_bucket.history["sdow-shared-transfer"]]
}

run "shared_transfer_bucket" {
  command = plan
  variables {
    cutover_bucket      = "sdow-shared-transfer"
    cutover_read_access = true
  }
  assert {
    condition     = google_storage_bucket_iam_member.cutover_reader[0].bucket == "sdow-shared-transfer" && google_storage_bucket_iam_member.cutover_writer[0].bucket == "sdow-shared-transfer"
    error_message = "Both cutover grants must target the shared transfer bucket."
  }
  assert {
    condition     = google_storage_bucket_iam_member.cutover_metadata[0].bucket == "sdow-shared-transfer" && google_storage_bucket_iam_member.cutover_metadata[0].role == "roles/storage.legacyBucketReader"
    error_message = "Cutover access must include bucket metadata access."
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
