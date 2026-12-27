mock_provider "google" {}

run "private_deployment_artifacts" {
  command = plan
  assert {
    condition = (
      google_storage_bucket.deployments.uniform_bucket_level_access &&
      google_storage_bucket.deployments.public_access_prevention == "enforced"
    )
    error_message = "Keep deployment artifacts private with uniform bucket-level access."
  }
}

run "dataset_bucket_defaults" {
  command = plan
  assert {
    condition = (
      google_storage_bucket.datasets.requester_pays &&
      google_storage_bucket.datasets.uniform_bucket_level_access &&
      google_storage_bucket.datasets.storage_class == "STANDARD"
    )
    error_message = "Keep uniform access, Requester Pays and Standard storage for current downloads."
  }
}
