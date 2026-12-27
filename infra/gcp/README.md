# GCP deployment

The active production VM is managed by the `production/` Terraform root. The `storage/` root manages the dataset, backup, and deployment buckets. See the [storage guide](../../docs/storage.md) for their purpose and access.

The VM installs a hash-verified application bundle, graph, and metadata from its deployment artifact path. It binds Gunicorn to loopback and serves HTTPS through nginx. On later boots, it reuses the installed graph when the recorded artifact identities and file sizes match. This fast check does not detect same-size disk corruption.

Changing startup configuration, artifact digests, VM size, disk settings, SSH keys, or other boot-time settings forces a VM replacement. **Do not apply a plan that replaces the active VM in place.** Prepare a separate candidate and follow the [replacement procedure](../../docs/deploying-a-new-server.md). Keep the active deployment artifacts until its VM and rollback option are retired.

## Review production configuration

The production root uses its existing state in the private GCS state bucket. Provide the public SSH key configured on the active VM and use your authenticated Google Cloud account:

```sh
export GOOGLE_OAUTH_ACCESS_TOKEN="$(gcloud auth print-access-token)"
export TF_VAR_ssh_public_key="$(cat /path/to/active-vm-ssh-key.pub)"
terraform -chdir=infra/gcp/production init -reconfigure
terraform -chdir=infra/gcp/production plan
```

Replace the key path with the actual public key. `-reconfigure` selects the configured backend without migrating state. Review the full plan before applying it. The access token is short-lived. Do not put tokens, private keys or credentials into Terraform variables or instance metadata.

`example/` is a template for a separate candidate with a private GCS state backend. Supply its backend bucket and prefix during initialization and configure its variables for the candidate. It creates a dedicated IAP SSH rule for the candidate's service account. Review the other firewall rules that also apply. The module does not move history, certificates, traffic, or the production IP. A candidate using different startup settings needs its own module and state.

## Prepare artifacts

Build an application bundle from the intended source revision. Compress the matching graph and metadata, then calculate their uncompressed SHA-256 values:

```sh
python3 infra/gcp/build_bundle.py /path/to/new/app.tar.gz
gzip -n -6 -c /path/to/new-dataset/graph.bin > /path/to/new/graph.bin.gz
gzip -n -6 -c /path/to/new-dataset/metadata.sqlite > /path/to/new/metadata.sqlite.gz
python3 -c 'import hashlib,sys; print(hashlib.file_digest(open(sys.argv[1], "rb"), "sha256").hexdigest())' /path/to/new-dataset/graph.bin
python3 -c 'import hashlib,sys; print(hashlib.file_digest(open(sys.argv[1], "rb"), "sha256").hexdigest())' /path/to/new-dataset/metadata.sqlite
```

The bundle command prints its SHA-256. Upload the three files to a unique path, using a dataset date and a unique deployment identifier:

```sh
gcloud storage cp --if-generation-match=0 /path/to/new/app.tar.gz /path/to/new/graph.bin.gz /path/to/new/metadata.sqlite.gz gs://sdow-prod-deployments/YYYYMMDD/DEPLOYMENT_ID/
```

Configure the candidate's `artifact_bucket`, `artifact_prefix`, and three digests. The downloader checks the bundle and the uncompressed data against those digests before installing them.

Do not include history, logs, TLS keys or credentials in the bundle. The VM needs sufficient disk for the decompressed dataset, history, operating system and the downloader's 2 GiB reserve. The current decompressed graph and metadata occupy about 7.93 GiB.

## Backups and health

The VM writes verified SQLite history backups to `sdow-prod-search-backups`. Uniform bucket access uses `backup_acl_mode = "uniform"`. A backup is created with a no-overwrite precondition and verified against its uploaded size and checksum. A candidate's weekly timer is enabled only after promotion, and the scheduled job runs only when the VM holds the configured production IP. See the [replacement procedure](../../docs/deploying-a-new-server.md) for transfer and restore checks.

Cutover grants normally use each VM's backup bucket. Set `cutover_bucket` and `cutover_acl_mode` when both VMs need to transfer through a different shared bucket. These settings affect temporary IAM grants without changing the VM's backup configuration.

The health check reports problems with the service, disk space, backup freshness and certificate. It writes fixed failure codes to the `sdow-health` Cloud Logging log; the HTTPS health signal continues to work if logging fails. Python application logs go to Cloud Logging without HTTP request metadata. Gunicorn output is available through `journalctl -u sdow-trial.service` and can include request URLs; keep it private. See the [storage guide](../../docs/storage.md) for application log details.

The VM installs Python dependencies from the hash-verified `requirements.lock`. Regenerate it with Python 3.13 and `pip-compile --generate-hashes --strip-extras --output-file infra/gcp/requirements.lock requirements.txt` when direct requirements change, and test the lock on Linux before deploying.

## Frontend previews

Same-repository PRs build the frontend without cloud credentials, then deploy a preview to Firebase Hosting in `sdow-staging` using the `sdow-hosting-preview` service account. Previews expire after the interval configured in the deployment workflow and call the production search API. Hosting Admin lets this account manage staging Hosting sites, but grants no production access.

The `staging-preview/` Terraform root manages the preview identity and trust. Its state is in `sdow-staging-tfstate` under `hosting-preview`; the bucket is private, versioned, and protected by seven-day soft delete. The staging project needs the Firebase Hosting, IAM, IAM Credentials, Security Token Service, Cloud Resource Manager, and Service Usage APIs.

The provider trusts a specific commit of the reusable deployment workflow. To update it, review and retain the new commit under a durable tag, temporarily allow both commit references in Terraform, and apply the reviewed staging plan. Update the caller to pin the new commit, verify a preview, then remove the old reference. Never trust a mutable tag or branch. Keep the workflow's Hosting headers and rewrites aligned with `firebase.json`.

## Frontend production deployment

Changes to the frontend and Hosting configuration on `main` trigger a Firebase Hosting deployment in `sdow-prod`. The build runs without cloud credentials; a separate job deploys the built files using the `sdow-hosting-prod` service account and GitHub Workload Identity Federation. The `hosting-production/` Terraform root manages its identity and trust, with state in `sdow-prod-tfstate-1e99c77d` under `hosting-production`. The provider accepts only the production workflow on `main` in this repository. Hosting Admin permits management of production Hosting sites.

Verify the live site after deployment. If a release is bad, use Firebase Hosting to roll back to a known-good release. Keep deployment workflows and their pinned actions under review.

## VM host monitoring

Each newly provisioned VM installs Google's Ops Agent asynchronously after application setup. The standard host metrics use the agent's default 60-second interval, including `agent.googleapis.com/memory/bytes_used` split into `cached`, `buffered`, `free`, `slab`, and `used`, as well as CPU, disk, and network metrics. The cached value covers the host's file cache; it does not isolate the SDOW graph or measure its cache hit rate. The installer retries independently if installation fails, and a monitoring failure does not prevent the application from starting. The VM service account has `roles/monitoring.metricWriter` and the `monitoring.write` access scope.

The agent configuration disables its default syslog pipeline and self-log collection, and excludes per-process metrics (which can contain command lines). Existing application logging is separate. Agent host metrics are billable after the shared Cloud Monitoring free allowance: Google lists 150 MiB per billing account per month, then $0.258 per MiB in the first paid tier. As a sizing example, ten scalar memory series sampled once a minute for 30 days are about 3.30 MiB per VM per month at eight billable bytes per sample; other enabled host metrics and other projects on the billing account add to that. Actual cardinality depends on the VM; inspect Metrics Management after deployment rather than assuming the example is the total. The agent may still emit its own health-check diagnostics to Cloud Logging. The vendored `google-ops-agent-repo.sh` is the Google installer captured on 2026-12-27 (SHA-256 `d8c492ff1a37036694ae3cd57ac31d241209a0b31c42ec6c6c713b4a97bcfd35`); review and update it deliberately. See [Google's pricing](https://cloud.google.com/products/observability/pricing) and [default agent metrics](https://docs.cloud.google.com/monitoring/api/metrics_opsagent).

This change affects new VMs. The current VM predates the Monitoring OAuth scope and cannot write these metrics until a deployment supplies it. Compute Engine requires the VM to be stopped to change its service-account scopes; follow the replacement procedure instead of applying an in-place replacement. The agent reports host memory and cache after the candidate has been deployed and has the required scope and IAM role.

On an otherwise idle Debian 13 e2-micro test VM, the agent collector and wrapper alone used approximately 214 MiB proportional set size (plus the logging process) after startup. This is a substantial share of its 1 GiB RAM and can displace graph page cache; measure ongoing footprint and latency impact before production rollout. The agent reported about 134 points per minute in that test. If all were billable scalar points and cardinality stayed fixed, that would be an upper estimate of about 44.2 MiB per 30-day month, or $11.40 before the shared free allowance. Some agent self-metrics are non-chargeable, and the real workload and other billing-account usage can change the actual cost.
