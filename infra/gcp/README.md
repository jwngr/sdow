# GCP deployment

The `production/` Terraform root manages the serving VM, its firewall rules and its private backup bucket. The `storage/` root manages the dataset and deployment buckets. See the [storage guide](../../docs/storage.md) for their purpose and access.

The VM installs a hash-verified application bundle, graph, and metadata from its deployment artifact path. It binds Gunicorn to loopback and serves HTTPS through nginx. On later boots, it reuses the installed graph when the recorded artifact identities and file sizes match. This fast check does not detect same-size disk corruption.

Changing startup configuration, artifact digests, VM size, disk settings, SSH keys, or other boot-time settings forces a VM replacement. **Do not apply a plan that replaces the active VM in place.** Prepare a separate candidate and follow the [replacement procedure](../../docs/deploying-a-new-server.md). Keep the active deployment artifacts until its VM and rollback option are retired.

## Review production configuration

Until the production root is reconciled, run the following checks at the revision used to provision the serving VM. The new startup template cannot boot the original source-only bundle.

The production root uses the state created when the serving VM was a candidate. The `candidates/` prefix is intentional. Use your authenticated Google Cloud account and the public SSH key configured on the active VM.

```sh
export GOOGLE_OAUTH_ACCESS_TOKEN="$(gcloud auth print-access-token)"
export TF_VAR_ssh_public_key="$(cat /path/to/active-vm-ssh-key.pub)"
terraform -chdir=infra/gcp/production init -reconfigure
terraform -chdir=infra/gcp/production state list
terraform -chdir=infra/gcp/production plan
```

Replace the key path with the actual public key. After a promotion, use `-reconfigure` to select the new backend. **Never migrate the previous state into the promoted deployment.** Expect a clean plan after reconciliation. Investigate any proposed changes before applying. The access token is short-lived. Do not put tokens, private keys or credentials into Terraform variables or instance metadata.

`example/` is a template for a separate candidate with a private GCS state backend. Supply its backend bucket and prefix during initialization and configure its variables for the candidate. It creates a dedicated IAP SSH rule for the candidate's service account. Review the other firewall rules that also apply. The module does not move history, certificates, traffic, or the production IP. A candidate using different startup settings needs its own module and state.

For compatible API code changes, follow the [in-place backend release guide](../../docs/deploying-backend-code.md). Keep the Terraform bootstrap artifact pins unchanged. Restore the recorded release on a fresh candidate before transferring history. The switch helper verifies both installations against the shared record.

## Search capacity

The current nginx configuration accepts up to 4 KiB per `POST /paths`, matching Flask. It keeps the per-IP rate of one search per second with a burst of two, and admits at most two simultaneous searches across clients. A browser's `OPTIONS /paths` preflight uses neither limit. Counting it as a search would delay the following JSON POST by about one second.

Rejections return JSON with CORS headers. HTTP 413 means the body was too large, 429 means the client exceeded its rate, and 503 means the search slots are busy. Flask can also return its own 503 for worker limits.

`POST /paths` returns paths, titles and URLs from local data. The browser can request descriptions and thumbnails separately with `POST /details` and up to 50 numeric page IDs. nginx gives details their own 4 KiB body limit, per-IP rate of three requests per second with a burst of two, and one concurrent POST across clients. Both routes exempt preflights. Excess detail requests are rejected immediately.

Gunicorn runs one process with four threads. With two searches and one detail request active, a thread is still available for `/ok` or a preflight. The nginx caps include body upload and response delivery. They apply to the proxy and can release a slot if an upstream request outlasts the proxy timeout.

These nginx limits and the four-thread Gunicorn configuration are current on the serving backend. A replacement candidate receives them through its bootstrap bundle.

## Prepare artifacts

Download `app.tar.gz` from the `backend-app-COMMIT` artifact of a successful Backend CI push run on `main`. Use the same bundle for provisioning and in-place releases. Both paths require the CI-built Linux x86-64 executable on new VMs. Keep older startup scripts paired with their original bundles. Calculate the bundle's SHA-256, then compress the matching graph and metadata and calculate their uncompressed SHA-256 values.

```sh
gh run download RUN_ID --repo jwngr/sdow --name backend-app-COMMIT --dir /path/to/new
python3 -c 'import hashlib,sys; print(hashlib.file_digest(open(sys.argv[1], "rb"), "sha256").hexdigest())' /path/to/new/app.tar.gz
gzip -n -6 -c /path/to/new-dataset/graph.bin > /path/to/new/graph.bin.gz
gzip -n -6 -c /path/to/new-dataset/metadata.sqlite > /path/to/new/metadata.sqlite.gz
python3 -c 'import hashlib,sys; print(hashlib.file_digest(open(sys.argv[1], "rb"), "sha256").hexdigest())' /path/to/new-dataset/graph.bin
python3 -c 'import hashlib,sys; print(hashlib.file_digest(open(sys.argv[1], "rb"), "sha256").hexdigest())' /path/to/new-dataset/metadata.sqlite
```

Use the first checksum as the application SHA-256. Upload the three files to a unique path, using a dataset date and a unique deployment identifier:

```sh
gcloud storage cp --if-generation-match=0 /path/to/new/app.tar.gz /path/to/new/graph.bin.gz /path/to/new/metadata.sqlite.gz gs://sdow-prod-deployments/YYYYMMDD/DEPLOYMENT_ID/
```

Configure the candidate's `artifact_bucket`, `artifact_prefix`, and three digests. The downloader checks the bundle and the uncompressed data against those digests before installing them.

Do not include history, logs, TLS keys or credentials in the bundle. The VM needs sufficient disk for the decompressed dataset, history, operating system and the downloader's 2 GiB reserve. The December 1, 2026 v1 graph and metadata occupy about 7.93 GiB. Local benchmarks on the same data put v3 with compact metadata at about 3.81 GiB (2.85 GiB graph and 0.95 GiB metadata, rounded). Measure the actual uncompressed files before provisioning. Rebuilding is required to realize the savings.

The startup script pins the artifact prefix and both data checksums. Changing them triggers VM replacement. For compatible [dataset updates](../../docs/deploying-a-dataset.md), leave the bootstrap pins unchanged. The [application deployer](../../docs/deploying-backend-code.md) leaves these files in place.

## Backups and health

The VM writes verified SQLite history backups to the dedicated bucket in `production/main.tf`. Backup and transfer buckets must use uniform access and explicitly enforce public access prevention. The Terraform operator needs permission to read bucket metadata. A backup is created with a no-overwrite precondition and verified against its uploaded size and checksum. A candidate's backup timer is enabled only after promotion, and the scheduled job runs only when the VM holds the configured production IP. See the [replacement procedure](../../docs/deploying-a-new-server.md) for transfer and restore checks.

For [Requester Pays](https://docs.cloud.google.com/storage/docs/requester-pays#use_and_access_requirements), verify the Terraform plan can read bucket metadata before the maintenance window, even when cutover access is disabled. `backup_billing_project` configures the VM only. If Terraform reports `UserProjectMissing`, check that its requests carry a billing project the operator can use, or use an operator who already has `resourcemanager.projects.createBillingAssignment` on the bucket project. Keep the candidate backup bucket free of Requester Pays unless required.

For replacement cutover, use the candidate's private uniform-access backup bucket as the shared transfer bucket. Set `cutover_bucket` and `cutover_read_access = true` on both VM modules; temporary object read/create grants are limited to `cutovers/`, while the modules also grant bucket object listing and metadata access. The [replacement procedure](../../docs/deploying-a-new-server.md) explains this workflow. These settings affect temporary IAM grants without changing either VM's backup configuration.

Daily backups start at 09:00 UTC with up to ten minutes of jitter. Health checks flag backups older than 36 hours to allow for scheduling and completion. Deploy and restore still require a verified backup within 24 hours. Run and verify a fresh backup if necessary.

The health check reports problems with the service, disk space, backup freshness and certificate. It writes fixed failure codes to the `sdow-health` Cloud Logging log; the HTTPS health signal continues to work if logging fails. Python application logs go to Cloud Logging without HTTP request metadata. Gunicorn output is available through `journalctl -u sdow-trial.service` and can include request URLs; keep it private. See the [storage guide](../../docs/storage.md) for application log details.

The VM installs Python dependencies from the hash-verified `requirements.lock`. Regenerate it with Python 3.13 and `pip-compile --generate-hashes --strip-extras --output-file infra/gcp/requirements.lock requirements.txt` when direct requirements change, and test the lock on Linux before deploying.

## Local system history

VMs install and enable Debian's `sysstat`, which collects local system activity in `/var/log/sysstat`. The `HISTORY` setting controls retention. Use `sar -r` for memory and cache history and `sar -B` for paging, including major faults. To inspect a previous day, pass `-f /var/log/sysstat/saDD`, replacing `DD` with the VM's day of the month. History stays on that VM and is lost when its disk is deleted; save it before retiring a VM if needed. Samples show trends and interval averages.

## Backend rehearsals

Use the [staging rehearsal runbook](../../docs/rehearsing-backend-releases.md) to set up an isolated VM and connect through IAP with OS Login.

## Frontend previews

Same-repository PRs build the frontend without cloud credentials, then deploy a preview to Firebase Hosting in `sdow-staging` using the `sdow-hosting-preview` service account. Previews expire after the interval configured in the deployment workflow and call the production search API. Hosting Admin lets this account manage staging Hosting sites, but grants no production access.

The `staging-preview/` Terraform root manages the preview identity and trust. Its state is in `sdow-staging-tfstate` under `hosting-preview`; the bucket is private, versioned, and protected by soft delete. The staging project needs the Firebase Hosting, IAM, IAM Credentials, Security Token Service, Cloud Resource Manager, and Service Usage APIs.

The provider trusts a specific commit of the reusable deployment workflow. To update it, review and retain the new commit under a durable tag, temporarily allow both commit references in Terraform, and apply the reviewed staging plan. Update the caller to pin the new commit, verify a preview, then remove the old reference. Never trust a mutable tag or branch. Keep the workflow's Hosting headers and rewrites aligned with `firebase.json`.

## Frontend production deployment

Changes to the frontend and Hosting configuration on `main` trigger a Firebase Hosting deployment in `sdow-prod`. The build runs without cloud credentials; a separate job deploys the built files using the `sdow-hosting-prod` service account and GitHub Workload Identity Federation. The `hosting-production/` Terraform root manages its identity and trust, with state in `sdow-prod-tfstate-1e99c77d` under `hosting-production`. The provider accepts only the production workflow on `main` in this repository. Hosting Admin permits management of production Hosting sites.

Verify the live site after deployment. If a release is bad, use Firebase Hosting to roll back to a known-good release. Keep deployment workflows and their pinned actions under review.
