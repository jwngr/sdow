mock_provider "google" {}

run "private_storage_retention" {
  command = plan
  assert {
    condition     = google_storage_bucket.backups.public_access_prevention == "enforced"
    error_message = "Backups must enforce public access prevention."
  }
  assert {
    condition     = google_storage_bucket.backups.soft_delete_policy[0].retention_duration_seconds == 604800
    error_message = "Deleted objects must have seven days of soft delete."
  }
  assert {
    condition     = one(google_storage_bucket.backups.lifecycle_rule[0].condition).age == 30 && toset(one(google_storage_bucket.backups.lifecycle_rule[0].condition).matches_prefix) == toset(["backups/", "cutovers/"])
    error_message = "Backups and cutover files must both expire after 30 days."
  }
}
