# Temporary test provider. Removed after the isolated live-channel test.
resource "google_iam_workload_identity_pool_provider" "github_test" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github-test"
  display_name                       = "GitHub Hosting isolated test"
  attribute_mapping = {
    "google.subject"          = "assertion.sub"
    "attribute.repository_id" = "assertion.repository_id"
  }
  attribute_condition = join(" && ", [
    "assertion.repository_id == '${local.repository_id}'",
    "assertion.repository_owner_id == '${local.owner_id}'",
    "assertion.event_name == 'pull_request'",
    "assertion.job_workflow_ref == 'jwngr/sdow/.github/workflows/trusted-production-hosting-test.yml@168d15165c66894d3a9cae2d3692758f5c9ac770'",
  ])
  oidc { issuer_uri = "https://token.actions.githubusercontent.com" }
}
