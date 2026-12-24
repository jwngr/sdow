# All Google resources are mocked; this never contacts or modifies GCP.
mock_provider "google" {}

variables {
  project_id          = "sdow-test"
  zone                = "us-central1-c"
  artifact_bucket     = "sdow-test-artifacts"
  service_account_id  = "sdow-test"
  instance_names      = ["candidate"]
  ssh_public_key      = "ssh-ed25519 AAAA-test"
  app_sha256          = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  graph_sha256        = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  metadata_sha256     = "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
  allow_empty_history = true
}

run "initial" {
  command = apply
}

run "unchanged" {
  command = plan
}

run "changed_hostname" {
  command = plan
  variables { hostname = "candidate.example.com" }
}

run "changed_backup" {
  command = plan
  variables { backup_bucket = "sdow-test-backups" }
}

run "changed_worker_mode" {
  command = plan
  variables { offline = true }
}

run "changed_machine" {
  command = plan
  variables { machine_type = "e2-small" }
}

run "new_candidate" {
  command = plan
  variables { instance_names = ["candidate", "candidate-2"] }
}

run "changed_app" {
  command = plan
  variables { app_sha256 = "dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd" }
}

run "changed_ssh_key" {
  command = plan
  variables { ssh_public_key = "ssh-ed25519 AAAA-different" }
}

run "changed_shared_config_and_new_candidate" {
  command = plan
  variables {
    hostname       = "candidate.example.com"
    instance_names = ["candidate", "candidate-2"]
  }
}
