terraform {
  required_version = ">= 1.5.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
  backend "gcs" {
    bucket = "sdow-staging-tfstate"
    prefix = "hosting-preview"
  }
}

provider "google" { project = "sdow-staging" }

locals {
  project_id     = "sdow-staging"
  project_number = "897093656770"
  repository_id  = "27011227"
  owner_id       = "4149793"
  # Keep the previous ref until the caller is merged, then remove it.
  workflow_refs = [
    "jwngr/sdow/.github/workflows/trusted-staging-preview.yml@20a36ed3cd98f5ce8d4763ec971993791b165e71",
    "jwngr/sdow/.github/workflows/trusted-staging-preview.yml@d5ca596b8a1e374974fabd64b1430e5937ead8ea",
  ]
}

resource "google_service_account" "preview" {
  account_id   = "sdow-hosting-preview"
  display_name = "SDOW staging Hosting preview deployer"
}

resource "google_iam_workload_identity_pool" "preview" {
  workload_identity_pool_id = "sdow-github-preview"
  display_name              = "SDOW GitHub preview deployments"
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.preview.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  display_name                       = "GitHub Actions"
  attribute_mapping = {
    "google.subject"          = "assertion.sub"
    "attribute.repository_id" = "assertion.repository_id"
  }
  attribute_condition = join(" && ", [
    "assertion.repository_id == '${local.repository_id}'",
    "assertion.repository_owner_id == '${local.owner_id}'",
    "assertion.event_name == 'pull_request'",
    "(${join(" || ", [for ref in local.workflow_refs : "assertion.job_workflow_ref == '${ref}'"])})",
  ])
  oidc { issuer_uri = "https://token.actions.githubusercontent.com" }
}

resource "google_service_account_iam_member" "github" {
  service_account_id = google_service_account.preview.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/projects/${local.project_number}/locations/global/workloadIdentityPools/${google_iam_workload_identity_pool.preview.workload_identity_pool_id}/attribute.repository_id/${local.repository_id}"
}

resource "google_project_iam_member" "preview" {
  for_each = toset([
    "roles/firebasehosting.admin",
    "roles/serviceusage.serviceUsageConsumer",
    "roles/serviceusage.apiKeysViewer",
  ])
  project = local.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.preview.email}"
}
