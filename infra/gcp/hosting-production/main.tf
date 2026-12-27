terraform {
  required_version = ">= 1.5.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
  backend "gcs" {
    bucket = "sdow-prod-tfstate-1e99c77d"
    prefix = "hosting-production"
  }
}

provider "google" { project = "sdow-prod" }

locals {
  project_id     = "sdow-prod"
  project_number = "831098865667"
  repository_id  = "27011227"
  owner_id       = "4149793"
  workflow_ref   = "jwngr/sdow/.github/workflows/firebase-hosting-merge.yml@refs/heads/main"
}

resource "google_service_account" "hosting" {
  account_id   = "sdow-hosting-prod"
  display_name = "SDOW production Hosting deployer"
}

resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "sdow-github-prod"
  display_name              = "SDOW GitHub production"
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  display_name                       = "GitHub Actions production"
  attribute_mapping = {
    "google.subject"          = "assertion.sub"
    "attribute.repository_id" = "assertion.repository_id"
  }
  attribute_condition = join(" && ", [
    "assertion.repository_id == '${local.repository_id}'",
    "assertion.repository_owner_id == '${local.owner_id}'",
    "assertion.event_name == 'push'",
    "assertion.ref == 'refs/heads/main'",
    "assertion.workflow_ref == '${local.workflow_ref}'",
  ])
  oidc { issuer_uri = "https://token.actions.githubusercontent.com" }
}

resource "google_service_account_iam_member" "github" {
  service_account_id = google_service_account.hosting.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/projects/${local.project_number}/locations/global/workloadIdentityPools/${google_iam_workload_identity_pool.github.workload_identity_pool_id}/attribute.repository_id/${local.repository_id}"
}

resource "google_project_iam_member" "hosting" {
  for_each = toset([
    "roles/firebasehosting.admin",
    "roles/serviceusage.serviceUsageConsumer",
    "roles/serviceusage.apiKeysViewer",
  ])
  project = local.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.hosting.email}"
}
