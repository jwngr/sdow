# Staging preview deployment

Frontend PR previews use the `sdow-staging` Firebase Hosting site. A build job has no cloud credentials; the pinned reusable workflow deploys its static artifact with the `sdow-hosting-preview` service account. Previews still use the production search API.

Terraform state is in the private, versioned `sdow-staging-tfstate` bucket under `hosting-preview`. The project needs Firebase Hosting, IAM, IAM Credentials, Security Token Service, Cloud Resource Manager, and Service Usage APIs enabled. The project grants the preview account Hosting Admin, Service Usage Consumer, and API Keys Viewer. Hosting Admin is broad within staging; it does not grant access to production.

The identity provider accepts only pull-request tokens from the expected numeric repository and owner and the pinned reusable workflow revision. The workflow independently rejects fork PRs, validates its build artifact, and fixes the target site and configuration. It never executes the built files.

When changing the trusted deployment workflow, first review and commit the new revision. Temporarily allow both the old and new exact `job_workflow_ref` values in Terraform and apply the reviewed staging plan; update the caller to use the new immutable revision and verify a preview; then remove the old value. Do not use a branch or mutable tag as a trusted revision. The deployment configuration in the trusted workflow must stay aligned with the production Hosting headers and rewrites.
