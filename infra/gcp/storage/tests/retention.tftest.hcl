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

run "only_archive_moves_to_coldline" {
  command = plan
  assert {
    condition = (
      google_storage_bucket.datasets.requester_pays &&
      google_storage_bucket.datasets.uniform_bucket_level_access &&
      google_storage_bucket.datasets.storage_class == "STANDARD" &&
      one(one(google_storage_bucket.datasets.lifecycle_rule).action).type == "SetStorageClass" &&
      one(one(google_storage_bucket.datasets.lifecycle_rule).action).storage_class == "COLDLINE" &&
      toset(one(one(google_storage_bucket.datasets.lifecycle_rule).condition).matches_prefix) == toset(["archive/"]) &&
      toset(one(one(google_storage_bucket.datasets.lifecycle_rule).condition).matches_storage_class) == toset(["STANDARD"])
    )
    error_message = "Keep the default Standard and transition only archived Standard objects to Coldline."
  }
}
