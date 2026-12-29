mock_provider "google" {
  mock_data "google_storage_bucket" {
    defaults = { uniform_bucket_level_access = true, public_access_prevention = "enforced" }
  }
}

variables {
  ssh_public_key = "ssh-ed25519 AAAA-test"
}

run "promoted_ingress" {
  command = plan

  assert {
    condition = alltrue([
      for rule in [google_compute_firewall.iap_ssh, google_compute_firewall.promoted_web, google_compute_firewall.candidate_isolation] :
      rule.direction == "INGRESS" && one(rule.target_service_accounts) == local.vm_account
    ])
    error_message = "All three ingress rules must target only the promoted VM's service account."
  }

  assert {
    condition = (
      google_compute_firewall.iap_ssh.priority < google_compute_firewall.candidate_isolation.priority &&
      one(google_compute_firewall.iap_ssh.source_ranges) == "35.235.240.0/20" &&
      one(google_compute_firewall.iap_ssh.allow).protocol == "tcp" &&
      one(one(google_compute_firewall.iap_ssh.allow).ports) == "22"
    )
    error_message = "Allow SSH only from IAP ahead of the deny rule."
  }

  assert {
    condition = (
      google_compute_firewall.promoted_web.priority < google_compute_firewall.candidate_isolation.priority &&
      one(google_compute_firewall.promoted_web.source_ranges) == "0.0.0.0/0" &&
      one(google_compute_firewall.promoted_web.allow).protocol == "tcp" &&
      toset(one(google_compute_firewall.promoted_web.allow).ports) == toset(["80", "443"]) &&
      one(google_compute_firewall.candidate_isolation.source_ranges) == "0.0.0.0/0" &&
      one(google_compute_firewall.candidate_isolation.deny).protocol == "all"
    )
    error_message = "Allow public HTTP and HTTPS ahead of the catch-all deny rule."
  }
}

run "promoted_backups" {
  command = plan

  assert {
    condition = (
      google_storage_bucket.candidate_backups.uniform_bucket_level_access &&
      google_storage_bucket.candidate_backups.public_access_prevention == "enforced" &&
      google_storage_bucket.candidate_backups.soft_delete_policy[0].retention_duration_seconds == 604800 &&
      length(google_storage_bucket.candidate_backups.lifecycle_rule) == 1 &&
      one(google_storage_bucket.candidate_backups.lifecycle_rule[0].action).type == "Delete" &&
      one(google_storage_bucket.candidate_backups.lifecycle_rule[0].condition).age == 30 &&
      toset(one(google_storage_bucket.candidate_backups.lifecycle_rule[0].condition).matches_prefix) == toset(["backups/", "cutovers/"])
    )
    error_message = "Keep backups private with 30-day expiration and seven days of soft delete."
  }
}
