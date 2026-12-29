# Deploy a replacement server

Prepare and verify a candidate before moving production traffic. The [GCP deployment guide](../infra/gcp/README.md) covers artifact preparation and Terraform configuration. The [storage guide](storage.md) describes bucket access and retention. Do not apply a Terraform plan that replaces the active VM in place.

## Before changing the bootstrap

Keep the serving deployment on its original Terraform revision, inputs and state through cutover. A change to the startup script would replace that VM. Apply the new bootstrap only to a separate candidate with a new state prefix. Use each VM's own Terraform revision for temporary IAM grants and verify that both plans change only the expected bucket grants.

New VMs require a CI bundle containing the executable worker. Check the active and previous releases before promotion. When moving from a source-only release, deploy two distinct prebuilt bundles on the serving VM, ending with the intended release. Redeploying the same digest leaves the previous release unchanged. Retain the previous disk and its original bootstrap artifacts for recovery. Test both releases in staging.

## Prepare the candidate

Follow the [backend release guide](deploying-backend-code.md) to prepare private target files for both VMs and initialize the serving release record if missing. Use the same private deployment bucket for both. Terraform still pins the original bootstrap. A new disk can start with an older application. Check [dataset status](deploying-a-dataset.md) on the serving VM. Use the selected graph, metadata and probe on the candidate unless planning a dataset change.

Name the VM and its dedicated service account `sdow-prod-api-YYYYMMDD-NN`, using the UTC deployment date and a two-digit sequence for deployments on the same day. Use the same name for both so their relationship is clear. A deployment on December 26, 2026 could use these names.

```hcl
service_account_id = "sdow-prod-api-20261226-01"
instance_names     = ["sdow-prod-api-20261226-01"]
disk_size_gb       = 24
```

Set `disk_size_gb = 24` explicitly for the new production candidate. The [example root](../infra/gcp/example/main.tf) defaults to 32 GiB. Leave the serving disk unchanged. Before promotion, check `df -h /opt/sdow` with the actual dataset installed and allow room for another dataset, a history snapshot and the downloader’s 2 GiB reserve. Keep the candidate’s disk size when reconciling the production root.

Use the Wikipedia dataset date and deployment identifier for the artifact path. A deployment on December 26 using the December 1 dataset would use `20261201/20261226-01/`. These dates can differ. Existing resources keep their names until they are retired.

1. Create a separate candidate with an immutable deployment artifact set, its own service account, a private backup bucket with uniform bucket-level access, and durable Terraform state. Use a new backup bucket for the candidate so disposable and live histories cannot collide. Keep the scheduled backup timer disabled until promotion. Keep the current VM and its artifacts available for rollback.
2. Prevent public access while testing. The default bootstrap leaves the service stopped with `HISTORY_RESTORE_REQUIRED`. Follow [Restore a candidate](deploying-backend-code.md#restore-a-candidate) to initialize disposable history, install TLS, verify the isolated backup, restore the selected application and reboot. Complete search probes before the final history copy. Keep the live VM running throughout preparation.
3. Install Python, `fuser`, and the Google Cloud CLI on both VMs, and copy `scripts/cutover_history.py` to each. Use the candidate's private uniform-access backup bucket as the shared transfer bucket. The transfer bucket must have `public_access_prevention = "enforced"`. Configure the temporary grants before the maintenance window.
   - Set `cutover_bucket` to that bucket and `cutover_read_access = true` on both VM modules. Leave the serving VM's `backup_bucket` unchanged to avoid replacement.
   - If the serving revision still accepts `cutover_acl_mode`, set it to `"uniform"` on that revision only. Otherwise it may inherit an older backup bucket's access mode.
   - Review both IAM plans. Verify object reads and writes are scoped to `cutovers/` and both identities can list objects and read bucket metadata.
4. Confirm free disk space for a history snapshot on the old VM and an additional copy on the candidate. Use private directories. Check the project, zone, VM names, reserved IP, certificate, health checks, backup timer and rollback plan.

Use [Let's Encrypt staging](https://letsencrypt.org/docs/staging-environment/) when testing or troubleshooting certificate issuance, such as with Certbot's `--dry-run`, to avoid using the production issuance limit. Staging certificates are not publicly trusted and do not pass the normal certificate verification. Once the candidate is ready, obtain and verify a production certificate before moving traffic; never install a staging certificate on the public server.

The transfer helper checks the destination bucket before each upload. It requires public access prevention to be explicitly set to `enforced`. An `inherited` setting is rejected even if an organization policy would enforce it.

On both VMs, install a persistent systemd condition before the maintenance window. The following commands prevent the service from starting while the pause marker exists, including after a reboot.

```sh
sudo install -d -m 755 /etc/systemd/system/sdow-trial.service.d
printf '[Unit]\nConditionPathExists=!/var/lib/sdow-control/cutover-paused\n' | sudo tee /etc/systemd/system/sdow-trial.service.d/sdow-cutover.conf >/dev/null
sudo systemctl daemon-reload
```

## Transfer history and switch traffic

A lossless cutover requires a brief search outage. Stop new searches and the history writer before the final snapshot. Keep them stopped until traffic has moved and the candidate is ready. Do not run multiple writers against divergent copies of the history.

1. If a backup is running, wait for it to finish. Stop the old VM's backup timer. Create the pause marker on both VMs, then stop both `sdow-trial.service` instances. Confirm both services are inactive and no process is using either history database. Keep both markers in place until the switch is complete.

   ```sh
   sudo touch /var/lib/sdow-control/cutover-paused
   sudo systemctl stop sdow-trial.service
   ```
2. Create and publish a snapshot as the account that can read the history and write to the transfer bucket. Use a private snapshot directory:

   ```sh
   python3 cutover_history.py snapshot --source /var/lib/sdow/searches.sqlite --directory /path/to/private/snapshots --stopped-service sdow-trial.service
   python3 cutover_history.py publish --manifest /path/to/private/snapshots/history-....json --bucket TRANSFER_BUCKET
   ```

   Replace `TRANSFER_BUCKET` with the shared transfer bucket selected above. If it uses Requester Pays, pass `--billing-project` and ensure both identities can use that billing project. Save the generation-pinned manifest URI printed by `publish`. The helper checks that the source service is stopped before and after snapshotting. It verifies the snapshot and uploads immutable objects. Keep the old writer stopped throughout the remaining steps.
3. Stop the candidate service and all other writers. Install the snapshot using its exact manifest URI:

   ```sh
   sudo python3 cutover_history.py install --manifest-uri 'gs://TRANSFER_BUCKET/cutovers/history-....sqlite.json#GENERATION' --destination /var/lib/sdow/searches.sqlite --service sdow-trial.service --owner sdowtrial --replace
   ```

   Use `--replace` only for disposable candidate history. The helper verifies the object generation, checksum, SQLite integrity, schema and row count before replacing the destination. If transfer or verification fails, leave the candidate stopped, remove the old VM's pause marker, then restart its service and backup timer.
4. Confirm the old service is still inactive, its history is not in use, the candidate is stopped, and the installed snapshot matches. Move the reserved IP:

   ```sh
   python3 scripts/switch_gcp_vm.py --project PROJECT --zone ZONE --old OLD_VM --new NEW_VM --address RESERVED_ADDRESS_NAME --expected-ip RESERVED_IP --old-target /private/active.json --new-target /private/candidate.json --candidate-checked --writes-paused
   ```

   Before stopping the serving VM, the switch reads and hashes the destination’s selected graph and metadata, then compares both datasets even when both VMs use their bootstrap files. Allow time for this full read during the write pause. Only for a deliberate dataset change, append `--allow-dataset-change GRAPH_SHA256 METADATA_SHA256` using the reviewed destination’s uncompressed file digests. Compare its dataset status with the saved build checksums. Keep the bootstrap digests in each target file unchanged. If either VM has rolled back since preparation, review both selections again.

   The command locks the release record, checks both pinned VM identities, persistent pauses and loaded service configurations over IAP, and refuses a release mismatch before stopping the old VM. If the candidate is stale, resume the old writer and timer, keep the candidate isolated, remove its pause marker and restart it, then repeat the backup, restore and final transfer. Never run initialization on existing history. It does not delete either VM or disk. If it stops the old VM but cannot complete the move, inspect both VMs and the reserved address and recover manually. The pause cannot be checked over SSH while the old VM is stopped.
5. On the candidate, record the production IP, start the service, enable scheduled backups and verify health before opening public traffic:

   ```sh
   echo 'RESERVED_IP' | sudo tee /etc/sdow/active-backup-ip >/dev/null
   sudo chmod 600 /etc/sdow/active-backup-ip
   sudo rm /var/lib/sdow-control/cutover-paused
   sudo systemctl start sdow-trial.service
   sudo systemctl enable --now sdow-backup.timer
   # systemctl start can return before Gunicorn has loaded the graph.
   ready=no
   for attempt in $(seq 1 60); do
     if curl -fsS --max-time 3 http://127.0.0.1:8000/ok >/dev/null; then ready=yes; break; fi
     sleep 3
   done
   test "$ready" = yes
   sudo systemctl start sdow-health.service
   ```

   Confirm HTTPS, a real search, history recording, backup freshness, alerts and certificate renewal. Create a fresh backup and independently restore and verify it. Retire only the exact disposable backup generations recorded during preparation so they cannot be mistaken for live recovery points. Remove temporary cutover grants after they are no longer needed. Once rollback is no longer needed, delete the exact snapshot and manifest generations used for the transfer. Check the transfer bucket's lifecycle and soft-delete settings before relying on automatic cleanup.

## Reconcile Terraform after promotion

In a separate PR, point `infra/gcp/production/` at the promoted deployment's existing backend bucket and prefix. Preserve its resource addresses, bootstrap settings, backup bucket and effective firewall rules. Update the [storage inventory](storage.md). Keep private keys, SSH inputs, state and plans outside Git.

Follow the [production plan checks](../infra/gcp/README.md#review-production-configuration) with `init -reconfigure`. Confirm the state lists the serving VM and the plan shows zero changes. If the plan only updates the saved instance IP to the verified reserved IP, review and apply a refresh-only plan, then rerun the normal plan. Leave the previous deployment's state and disk intact for rollback.

## Rollback and cleanup

Before moving traffic back, ensure the old disk still matches the selected release. If it has fallen behind, prepare a fresh candidate with the recorded release or complete a verified release rollback on the serving VM first. Then create the pause marker on the new VM, drain requests and stop its history writer. Start the old VM without a public IP. Its pause marker must still be present and its service stopped.

If the retained VM used an in-place dataset update, check its active pair against the saved deployment record. When reversing a dataset change, pass that pair’s checksums to `--allow-dataset-change`, even if they differ from the retained VM’s original bootstrap files.

Snapshot and transfer the new VM's latest history back to the old service, verify the installed database, then move the IP. Remove the pause marker on the old VM and resume its service and backup timer. Moving the IP alone does not copy searches back. If history cannot be verified, keep writes paused while investigating.

Retain both VMs, their disks and deployment artifacts until the new service is healthy and serving traffic and a new backup has been restored and verified. Once rollback is no longer needed, complete the following cleanup.

1. Retire the old VM and disk. The switch helper does not delete either resource.
2. Identify the old deployment's exact artifact prefix in `sdow-prod-deployments`. Check the active VM's configuration and any retained rollback deployments to confirm none uses it.
3. Preserve any bundle referenced by `releases/current.json` (including its previous release). Delete only unreferenced objects under that old prefix and verify that the active deployment's application bundle, graph and metadata remain available. Do not delete the shared bucket or the active artifact set.

Deployment artifacts have no age-based deletion rule because an active VM may need them to rebuild. Follow the [storage guide](storage.md) for their retention and access.
