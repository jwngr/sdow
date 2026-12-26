# All Google resources are mocked; this never contacts or modifies GCP.
mock_provider "google" {
  mock_data "google_storage_bucket" {
    defaults = { uniform_bucket_level_access = false }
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
    values = { uniform_bucket_level_access = true }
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
    values = { uniform_bucket_level_access = true }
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
    values = { uniform_bucket_level_access = true }
  }
}
