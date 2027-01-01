# Production storage

| Storage | Location | Purpose | Access |
| --- | --- | --- | --- |
| `sdow-prod-datasets` | `us-central1` | Published graphs, metadata, and historical datasets | Public object read, restricted publishing, Requester Pays |
| `/var/lib/sdow/searches.sqlite` | Production VM | [Live search history](#live-search-history) | Private |
| [`sdow-prod-backups-20261229-01`](../infra/gcp/production/main.tf) | `US` multi-region | Active search backups and cutover recovery files | Private |
| `sdow-prod-deployments` | `us-central1` | Application, graph, and metadata for each retained deployment | Private |
| `sdow-prod-tfstate-1e99c77d` | `us-central1` | Terraform state | Private, infrastructure administrators |
| Cloud Logging | Managed logging | Application logs | Restricted through Cloud Logging IAM |

All buckets use uniform bucket-level access. Private buckets enforce public access prevention. Review project and inherited IAM as well as bucket permissions.

## Datasets

The datasets bucket contains only public material. Requester Pays requires downloaders to supply an eligible billing project. The bucket's project pays for storage. Deploy a published dataset separately to update the running server.

The [current download](data-source.md#latest) lives in `latest/` (Standard). The [publisher](building-wikipedia-graph.md#publish-a-dataset) also writes each release to `archive/YYYYMMDD/` (Coldline), with a graph-format subdirectory when that date already contains another packed format. Budget for retrieval fees and minimum storage charges. Keep [historical exports](data-source.md#all-releases) and reports indefinitely.

## Live search history

Keep live search history indefinitely to compare search popularity over time. Preserve the full database across graph updates and VM replacements. Keep it and all copies private. Revisit retention before expanding the [search history schema](data-source.md#search-history-schema).

Each successful `POST /paths` commits one history row before responding, including searches with no path. If the writer stays busy or SQLite fails, the API returns HTTP 503. Each request is independent. A client retry after a lost response can record the same search again.

The VM’s local `/ok` check takes the writer lock and checks the table without inserting a row. It cannot detect every commit failure. Monitor `history_write_failed` and `history_probe_failed` alongside search 503s.

The API requests SQLite write-ahead logging (WAL) at startup. If a lock prevents the switch, the worker keeps the existing journal mode and logs `history_wal_setup_busy`. Both modes use full synchronization.

Keep the `-wal` and `-shm` files private alongside `searches.sqlite`. A live copy of the main file alone can omit committed searches. Use the SQLite backup API or the [cutover snapshot command](deploying-a-new-server.md) for a consistent copy. WAL mode persists across application rollbacks.

## Search backups

Each backup contains the full search history. Backup and cutover files in the production backup bucket follow its [configured lifecycle and soft-delete settings](../infra/gcp/production/main.tf). Deleting these files leaves the live database unchanged.

The VM service account can create backups. Authorized operators can read and restore them. Monitor backup freshness and test restores regularly.

Backups use UTC timestamps in `backups/YYYYMMDD-HHMM/searches.sql.gz`. If a backup already exists for that minute, retry in a later minute.

Remove temporary cutover access when the transfer is complete. Delete the transfer snapshot and manifest after the rollback window. Automatic deletion is asynchronous.

## Deployment artifacts

The private `releases/current.json` selects the active and previous bundles. Either may point into a bootstrap prefix. Preserve those objects during cleanup. Only the operator writes the record and its temporary `releases/operation.lock`. Keep the active and rollback application bundles and revision records under `apps/SHA256/` alongside all required bootstrap sets. Check the [release record](deploying-backend-code.md) before retiring any prefix.

Each deployment has an immutable set in `sdow-prod-deployments` containing its application bundle, graph, and metadata. Its path includes the dataset date and a unique deployment identifier. Record the expected hashes and prevent overwrites.

The VM normally serves from its own disk, but can need these artifacts to rebuild. Keep the active set. During a deployment, keep the old and new sets until the new VM is healthy and serving traffic and a new backup has been restored and verified. Then retire the old VM and rollback option, confirm nothing needs the old set, and remove it.

## State and logs

Terraform state is private, versioned, and protected by soft delete. Keep a tested state recovery path.

The application's Cloud Logging handler omits HTTP request metadata, and its own events omit search titles and IDs. No-path events include duration, redirect flags, and the deployment's application and graph digests. Gunicorn access output remains in the VM's systemd journal and can contain request URLs; keep it private.
