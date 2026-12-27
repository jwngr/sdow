# Production storage

| Storage | Location | Purpose | Access |
| --- | --- | --- | --- |
| `sdow-prod-datasets` | `us-central1` | Published graphs, metadata, and historical datasets | Public object read, restricted publishing, Requester Pays |
| `sdow-prod-backups-20261227-02` | `US` multi-region | Active search backups and cutover recovery files | Private |
| `sdow-prod-search-backups` | `US` multi-region | Previous deployment's backups | Private |
| `sdow-prod-deployments` | `us-central1` | Application, graph, and metadata for each retained deployment | Private |
| `sdow-prod-tfstate-1e99c77d` | `us-central1` | Terraform state | Private, infrastructure administrators |
| Cloud Logging | Managed logging | Application logs | Restricted through Cloud Logging IAM |

All buckets use uniform bucket-level access. Private buckets enforce public access prevention. Review project and inherited IAM as well as bucket permissions.

## Datasets

The datasets bucket contains only public material. Requester Pays requires downloaders to supply an eligible billing project. The bucket's project pays for storage. Deploy a published dataset separately to update the running server.

The [current download](data-source.md#latest) lives in `latest/` (Standard). The [publisher](building-wikipedia-graph.md#publish-a-dataset) writes previous versions directly to `archive/YYYYMMDD/` (Coldline). Budget for retrieval fees and a 90-day minimum storage duration. Keep [historical exports](data-source.md#all-releases) and reports indefinitely.

## Search backups

Use the bucket in [the production root](../infra/gcp/production/main.tf) for current restores. The previous bucket remains in the separate [storage root](../infra/gcp/storage/main.tf).

The VM service account can create backups. An authorized operator can read and restore them. Grant temporary access when needed for a cutover and remove it afterward. Monitor backup freshness and periodically verify restoration.

Weekly backups use the UTC date and time in `backups/YYYYMMDD-HHMM/searches.sql.gz`. Backups are never overwritten; if one already exists for that minute, retry in a later minute.

Search backups and cutover transfer files become eligible for deletion at 30 days of object age. Soft delete retains deleted objects for seven more days. Lifecycle deletion is asynchronous. Remove a transfer snapshot and manifest after the rollback window rather than relying on the lifecycle rule.

## Deployment artifacts

The private `releases/current.json` selects the active and previous bundles. Either may point into a bootstrap prefix. Preserve those objects during cleanup. Only the operator writes the record and its temporary `releases/operation.lock`. Keep the active and rollback application bundles and revision records under `apps/SHA256/` alongside all required bootstrap sets. Check the [release record](deploying-backend-code.md) before retiring any prefix.

Each deployment has an immutable set in `sdow-prod-deployments` containing its application bundle, graph, and metadata. Its path includes the dataset date and a unique deployment identifier. Record the expected hashes and prevent overwrites.

The VM normally serves from its own disk, but can need these artifacts to rebuild. Keep the active set. During a deployment, keep the old and new sets until the new VM is healthy and serving traffic and a new backup has been restored and verified. Then retire the old VM and rollback option, confirm nothing needs the old set, and remove it.

## State and logs

Terraform state is private, versioned, and protected by soft delete. Keep a tested state recovery path.

The application's Cloud Logging handler omits HTTP request metadata, and its own events omit search titles and IDs. No-path events include duration, redirect flags, and the deployment's application and graph digests. Gunicorn access output remains in the VM's systemd journal and can contain request URLs; keep it private.
