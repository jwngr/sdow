# Deploy backend code on the current VM

Use this manual procedure only for reviewed, backward-compatible Python, locked dependency and Rust changes. The running service must support the installed graph, metadata and history schema. Host packages, systemd options, TLS, nginx, backups and database migrations are outside this procedure. Keep using the [replacement procedure](deploying-a-new-server.md) for infrastructure or dataset changes.

## Prepare

Use a trusted checkout of the deployment tooling, Python 3.11+, Git and an authenticated Google Cloud CLI. The operator needs existing IAP SSH access with passwordless sudo and permission to create objects in the private deployment bucket. The VM uses its existing bucket reader. Do not change Terraform inputs or project-wide SSH metadata.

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

## Release

```sh
target=/private/target.json
python3 scripts/deploy_gcp_app.py status --target "$target"
python3 scripts/deploy_gcp_app.py deploy --target "$target" --revision HEAD --dry-run
python3 scripts/deploy_gcp_app.py deploy --target "$target" --revision HEAD
```

Dry run resolves the local revision without contacting the cloud. Review the resolved commit before releasing. The command reads tracked bundle inputs from Git, checks the VM and uploads an immutable bundle and revision record under `apps/SHA256/`. It prepares the new environment while the old API serves. Allow for CPU and page-cache pressure on small machines. Activation restarts the service and briefly interrupts searches. Check HTTPS, expected release, search history, resource use and the health service afterward.

For first adoption, deploy the original application unchanged using `--artifact 'gs://BUCKET/PREFIX/app.tar.gz#SHA256'` instead of `--revision`. Here the suffix is the expected application checksum. This is also how to reuse a retained bundle. Older bundles may still log the bootstrap checksum. Compare the running directory in `status` with the recorded active release.

Keep the adjacent `.active` receipt and original artifact URIs in private durable operator storage. Update the record after every change. A lost connection or local receipt failure can occur after activation. Check VM status before retrying. Retain the bootstrap, active and previous bundles and their revision records. A clean replacement starts with the Terraform bootstrap version. Reapply the intended compatible artifact and verify it before promotion.

## Reclaim disk space manually

Each prepared release keeps its own virtual environment and Rust binary under `/opt/sdow/releases/`. Nothing prunes them automatically. Check `df -h /opt/sdow` and `sudo du -sh /opt/sdow/releases/*` before a release. Preparation requires at least 3 GiB free to start. Allow extra space for builds and history backups.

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

Choose one recovery operation based on status. A failed switch attempts to restore and verify the prior release automatically. Use `recover` for pending work after interruption or unverified rollback, `rollback` for the previous successful release, or `bootstrap` for the original installation. Preserve pending state until recovery succeeds. Never bypass a cutover pause.

If the tooling is unavailable, confirm that history is safe, no switch is running and no pause is in effect. Move only `/etc/systemd/system/sdow-trial.service.d/sdow-release.conf` to a private recovery directory. Run `sudo systemctl daemon-reload`, `sudo systemctl reset-failed sdow-trial.service` and `sudo systemctl restart sdow-trial.service`. Verify bootstrap health and a search. Preserve the override for investigation. If an activation is pending, leave the control record in place and investigate before proceeding. Otherwise, after verifying bootstrap, archive `/var/lib/sdow-control/application.json` alongside the override if present. Confirm `status` reports bootstrap as both active and running before resuming deployments. Never alter `/opt/sdow/.ready`, the dataset or history during recovery.

Before first adoption, run the [disposable VM rehearsal](rehearsing-backend-releases.md).
