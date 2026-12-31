# Deploy backend code on the current VM

Use this manual procedure only for reviewed, backward-compatible Python, locked dependency and Rust changes. The running service must support the installed graph, metadata and history schema. Host packages, systemd options, TLS, nginx, backups and database migrations are outside this procedure. Keep using the [replacement procedure](deploying-a-new-server.md) for infrastructure changes. Use the [dataset deployer](deploying-a-dataset.md) for compatible data updates.

## Prepare

Use a trusted checkout of the deployment tooling, Python 3.11+, Git, an authenticated Google Cloud CLI, and an authenticated GitHub CLI for `--revision`. Install the storage client with `python3 -m pip install -r scripts/requirements-datasets.txt`. The operator needs existing IAP SSH access with passwordless sudo, read and create access to the private deployment bucket, and permission to replace and delete objects under `releases/`. Use one bucket per service, shared by its active and candidate VMs. The VM uses its existing bucket reader. Do not change Terraform inputs or project-wide SSH metadata.

Keep a private JSON file outside the checkout. Substitute the reviewed project, zone, VM name, numeric instance ID (as a string), artifact bucket, SSH user, absolute paths to an existing private key and verified known-hosts file, and three lowercase SHA-256 values from the bootstrap configuration. Verify the SSH host key independently before pinning it. Use a small, known successful public search on this dataset. The example path contains synthetic page IDs. Probes intentionally insert history rows before and after activation. Never copy a user's query into this file.

```json
{
  "project": "example-project", "zone": "us-central1-c",
  "instance": "example-api", "id": "123456789",
  "bucket": "example-deployments", "user": "operator",
  "key": "/private/key", "hosts": "/private/known_hosts",
  "digests": {"app": "APP_SHA", "graph": "GRAPH_SHA", "metadata": "METADATA_SHA"},
  "probe": {"source": "A", "target": "B", "path": [1, 2]}
}
```

Before changing a serving VM, verify that no cutover, bootstrap or other release is in progress. Check memory and free space. Run `sudo systemctl start sdow-backup.service` on the active history writer, then independently restore and check that backup. The deploy command checks for a successful upload marker within 24 hours. It cannot prove restorability. A disposable candidate must use its own isolated backup destination.

If you will run multiple commands against the same VM, you can start a persistent IAP tunnel and OpenSSH `ControlMaster` once (`python3 scripts/iap_ssh.py start --target /private/target.json`) and stop it when finished (`python3 scripts/iap_ssh.py stop --target /private/target.json`). `deploy_gcp_app.py`, `deploy_gcp_dataset.py`, and `switch_gcp_vm.py` automatically reuse an active session for that exact target.

## Record the serving release once

Run `status` first. If `intended` is null, check the VM identity, running release and retained artifact against deployment records. Confirm this VM holds the reserved IP and has the matching promotion marker. Then run the following command on the operator machine.

```sh
python3 scripts/deploy_gcp_app.py publish --target /private/target.json
```

This verifies a search, IP ownership and bundle checksum. Bundles that support the loopback history probe must also confirm that this specific search committed its history row. For earlier bundles, including older bootstrap and rollback targets, the tool checks for a new history row matching the probe’s page IDs. A concurrent search for the same pair can satisfy that check. It initializes private `releases/current.json` with the serving bundle URI and SHA-256. Initial publication has no previous entry. Keep older recovery artifacts separately. Only use `publish` again to reconcile a known, healthy installation after an interrupted operation.

Keep status output and local receipts private. SSH errors suppress remote diagnostics to avoid disclosing target and probe details. If SSH fails, inspect both the service and the private release record before retrying.

## Release

```sh
target=/private/target.json
python3 scripts/deploy_gcp_app.py status --target "$target"
python3 scripts/deploy_gcp_app.py deploy --target "$target" --revision HEAD --dry-run
python3 scripts/deploy_gcp_app.py deploy --target "$target" --revision HEAD
```

Dry run resolves the local revision without contacting the cloud. Review the resolved commit before releasing. The command downloads the bundle from a successful Backend CI push build of that exact commit on `main` in `jwngr/sdow`. It checks the VM and uploads the bundle to `apps/SHA256/app.tar.gz` and the commit record to `apps/SHA256/revisions/COMMIT.json`. The bundle includes the tested Linux x86-64 Rust worker. The VM installs the locked Python dependencies while the old API serves. GitHub build artifacts follow the repository’s Actions retention policy. After a release is uploaded to Cloud Storage, use the retained bundle there even after its GitHub artifact expires. Activation checks the dataset directory loaded by systemd before restart and verifies it again on the running process before accepting the release. A conflicting dataset override blocks activation. The restart briefly interrupts searches. Check HTTPS, expected release, search history, resource use and the health service afterward.

To reuse a retained bundle, use `--artifact 'gs://BUCKET/PREFIX/app.tar.gz#SHA256'` instead of `--revision`. Here the suffix is the expected application checksum. Source-only bundles require a legacy VM with a compiler. Use bundles containing `rust-search` for both active and rollback releases on new VMs. Compare the running directory in `status` with the recorded active release.

A successful deploy, rollback or return to bootstrap updates the shared record. It keeps the former active bundle as `previous` when the digest changes. Keep both referenced objects, their revision records and every required bootstrap set. The adjacent `.active` receipt describes only one VM. In `status`, compare `running` and `active` with `intended.active.sha256`. For `bootstrap`, use the target's `digests.app`. A replacement disk can have a different local `previous`.

## Restore a candidate

Use a separate private backup bucket for each VM. The deployment bucket is shared. Confirm public traffic is blocked, the candidate has no promotion marker and its backup timer is disabled. Leave `allow_empty_history` at its default of false. Verify the dataset and check that startup reported `HISTORY_RESTORE_REQUIRED`.

On the operator machine, supply both private targets. The command checks the serving VM's IP and compares the two backup destinations. It creates an empty database on the inactive candidate only if no history exists, then starts the API. Skip initialization when retrying with an existing disposable database.

```sh
live=/private/active.json
candidate=/private/candidate.json
python3 scripts/deploy_gcp_app.py init-candidate --target "$candidate" --serving-target "$live"
```

Install and verify the [candidate certificate](deploying-a-new-server.md#prepare-the-candidate). Check the API and run `sudo systemctl start sdow-backup.service` on the candidate. Record the exact disposable backup object and generation. Independently restore it into a separate database and verify its integrity and row count. Check `sdow-health.service`. Run the following commands before pausing writes.

```sh
python3 scripts/deploy_gcp_app.py restore --target "$candidate" --serving-target "$live"
python3 scripts/deploy_gcp_app.py status --target "$candidate"
```

The tool selects the recorded bundle, installs it on the candidate, and verifies search and history using the checks described for publication. The shared record stays unchanged. Reboot and verify again before pausing writers. Repeat if a deployment changes the record during preparation. Stop if the selected application is incompatible with the new dataset or host. Plan a coordinated migration for that case.

## Reclaim disk space manually

Release preparation flushes the filesystem before it marks a new installation ready. This does not repair releases installed before that safeguard: if an existing release is suspected to be corrupt, replace the candidate or follow a reviewed recovery procedure before using it.

Each prepared release keeps its own virtual environment and Rust binary under `/opt/sdow/releases/`. Nothing prunes them automatically. Check `df -h /opt/sdow` and `sudo du -sh /opt/sdow/releases/*` before a release. Preparation requires at least 3 GiB free to start. After an interrupted preparation, verify release and lock status before retrying. Before checking free space, the installer reclaims any directory for that release it marked as unfinished or began cleaning up. Allow extra space for builds and history backups.

1. Run `python3 scripts/deploy_gcp_app.py status --target "$target"`. Stop if an activation is pending, the running and active releases differ, or the result disagrees with the private receipt. Resolve any discrepancy before cleanup.
2. Keep the active, running and previous releases, any additional rollback candidates, and all unfinished or unfamiliar directories. Select one retired release by its full 64-character digest. Check its `release.json` and confirm the matching artifact is retained off the VM.
3. On the VM, open a root shell with `sudo flock --nonblock /run/sdow-bootstrap.lock /bin/bash`. If the lock is busy, wait until the operation finishes and start over. While holding it, recheck `/var/lib/sdow-control/application.json`, `systemctl cat sdow-trial.service` and `readlink /proc/$(systemctl show -p MainPID --value sdow-trial.service)/cwd`. Stop if state is missing, changed or pending, a cutover is paused, or any service still references the selected directory. The CLI also takes this lock, so run it outside the shell.
4. Remove only the exact reviewed directory directly under `/opt/sdow/releases/`. Never use a wildcard, age cutoff or symlink. Leave the original installation, `.ready`, dataset, history, control files and cloud artifacts alone. Exit the shell to release the lock. Recheck disk space, release status, HTTPS health and a known search.

## Recovery

```sh
python3 scripts/deploy_gcp_app.py status --target "$target"
python3 scripts/deploy_gcp_app.py recover --target "$target"
python3 scripts/deploy_gcp_app.py rollback --target "$target"
python3 scripts/deploy_gcp_app.py bootstrap --target "$target"
```

Check `status` before retrying. A failed activation normally restores and verifies the prior release automatically. Never bypass a cutover pause.

| Situation | Action |
| --- | --- |
| Activation pending or automatic recovery failed | Run `recover`. Preserve pending state until it succeeds. |
| The VM changed but publication failed | Run `reconcile` to reinstall the recorded active bundle, even if the unrecorded release is unhealthy. To keep a known healthy change, verify it and run `publish` on the serving VM. |
| The unrecorded bundle is missing from storage | Restore the exact verified object at its original URI before publishing, or reconcile first and redeploy from a verified copy. |
| A warning reports no verified rollback bundle | If cutover detects a missing previous bundle, run `publish` on the verified serving VM to refresh its availability first. Check `intended.unavailable_previous` in private status output. Restore the exact original bundle and verify its checksum, then run `publish` on the healthy serving VM. Confirm `previous` is available again. A missing bundle cannot be selected by `rollback`. |
| Undo a recorded change | Run `rollback`. This selects the shared previous release, which a fresh disk may need to download and build. |
| Return to the VM's original installation | Run `bootstrap` and verify the updated shared record. |

Use the same `--target "$target"` argument for each command. Never publish from a candidate.

Release and cutover operations share a generation-protected `releases/operation.lock`. It has no timeout. If interrupted, check both operator processes and remote work, including the VM bootstrap locks, and inspect the IP, pause markers and release state. Only after confirming the operation has ended, remove the exact observed lock generation with `gcloud storage rm --if-generation-match=GENERATION gs://BUCKET/releases/operation.lock`. Recheck status. Never delete the release record to clear a lock.

If the tooling is unavailable, confirm that history is safe, no switch is running and no pause is in effect. Move only `/etc/systemd/system/sdow-trial.service.d/sdow-release.conf` to a private recovery directory. Run `sudo systemctl daemon-reload`, `sudo systemctl reset-failed sdow-trial.service` and `sudo systemctl restart sdow-trial.service`. Verify bootstrap health and a search. Preserve the override for investigation. If an activation is pending, leave the control record in place and investigate before proceeding. Otherwise, after verifying bootstrap, archive `/var/lib/sdow-control/application.json` alongside the override if present. Confirm `status` reports bootstrap as both active and running and reconcile the shared record before resuming deployments. Never alter `/opt/sdow/.ready`, the dataset or history during recovery.

Before first adoption, run the [disposable VM rehearsal](rehearsing-backend-releases.md).
