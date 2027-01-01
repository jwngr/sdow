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
  assert {
    condition     = strcontains(local.startup, "--workers 1 --worker-class gthread --threads 4 ")
    error_message = "New candidates need a spare thread for health checks during searches and detail requests."
  }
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

run "changed_gunicorn_threads" {
  command = plan
  variables { gunicorn_threads = 2 }
  assert {
    condition     = strcontains(local.startup, "--worker-class gthread --threads 2 ")
    error_message = "The serving VM must retain its original Gunicorn command."
  }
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
