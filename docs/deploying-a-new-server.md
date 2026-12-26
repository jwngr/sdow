# Deploy a replacement server

Prepare and verify a candidate before moving production traffic. The [GCP deployment guide](../infra/gcp/README.md) covers artifact preparation and Terraform configuration. The [storage guide](storage.md) describes bucket access and retention. Do not apply a Terraform plan that replaces the active VM in place.

## Prepare the candidate

Name the VM and its dedicated service account `sdow-prod-api-YYYYMMDD-NN`, using the UTC deployment date and a two-digit sequence for deployments on the same day. Use the same name for both so their relationship is clear. A deployment on December 26, 2026 could use these names.

```hcl
service_account_id = "sdow-prod-api-20261226-01"
instance_names     = ["sdow-prod-api-20261226-01"]
```

Use the Wikipedia dataset date and deployment identifier for the artifact path. A deployment on December 26 using the December 1 dataset would use `20261201/20261226-01/`. These dates can differ. Existing resources keep their names until they are retired.

1. Create a separate candidate with an immutable deployment artifact set, its own service account, a private backup bucket, and durable Terraform state. Keep the current VM and its artifacts available for rollback.
2. Prevent public access to the candidate while testing. Install a valid HTTPS certificate without putting private keys in metadata. Verify the graph, application, certificate, health check, backup and independent restore. Reboot the candidate and verify that it reuses its installed graph.
3. Install Python and the Google Cloud CLI on both VMs, and copy `scripts/cutover_history.py` to each. Grant temporary cutover access to the old and new VM identities in the private backup bucket. Both need to create and read objects under `cutovers/`. The transfer client also needs bucket listing permission. For a uniform bucket, use `backup_acl_mode = "uniform"` and set `cutover_read_access = true` for both VM modules. Review the IAM plans and verify access before the maintenance window.
4. Confirm free disk space for a history snapshot on the old VM and an additional copy on the candidate. Use private directories. Check the project, zone, VM names, reserved IP, certificate, health checks, backup timer and rollback plan.

## Transfer history and switch traffic

A lossless cutover requires a brief search outage. Stop new searches and the history writer before the final snapshot. Keep them stopped until traffic has moved and the candidate is ready. Do not run multiple writers against divergent copies of the history.

1. Stop the old VM's backup timer and `sdow-trial.service`. Confirm the service is inactive and no process is using its history database. If a backup is running, wait for it to finish first.
2. Create and publish a snapshot as the account that can read the history and write to the transfer bucket. Use a private snapshot directory:

   ```sh
   python3 cutover_history.py snapshot --source /var/lib/sdow/searches.sqlite --directory /path/to/private/snapshots --stopped-service sdow-trial.service
   python3 cutover_history.py publish --manifest /path/to/private/snapshots/history-....json --bucket sdow-prod-search-backups --acl-mode uniform
   ```

   Save the generation-pinned manifest URI printed by `publish`. The helper checks that the source service is stopped before and after snapshotting. It verifies the snapshot and uploads immutable objects. Keep the old writer stopped throughout the remaining steps.
3. Stop the candidate service and all other writers. Install the snapshot using its exact manifest URI:

   ```sh
   sudo python3 cutover_history.py install --manifest-uri 'gs://sdow-prod-search-backups/cutovers/history-....sqlite.json#GENERATION' --destination /var/lib/sdow/searches.sqlite --service sdow-trial.service --owner sdowtrial --replace
   ```

   Use `--replace` only for disposable candidate history. The helper verifies the object generation, checksum, SQLite integrity, schema and row count before replacing the destination. If transfer or verification fails, leave the candidate stopped and restore service on the old VM.
4. Confirm the old service is still inactive, its history is not in use, the candidate is stopped, and the installed snapshot matches. Move the reserved IP:

   ```sh
   python3 scripts/switch_gcp_vm.py --project PROJECT --zone ZONE --old OLD_VM --new NEW_VM --address RESERVED_ADDRESS_NAME --expected-ip RESERVED_IP --candidate-checked --writes-paused
   ```

   The command stops the old VM and moves the IP. It does not delete either VM or disk. If its result is uncertain, inspect both VMs and the reserved address before rerunning it.
5. On the candidate, record the production IP, start the service, enable scheduled backups and verify health before opening public traffic:

   ```sh
   echo 'RESERVED_IP' | sudo tee /etc/sdow/active-backup-ip >/dev/null
   sudo chmod 600 /etc/sdow/active-backup-ip
   sudo systemctl start sdow-trial.service
   sudo systemctl enable --now sdow-backup.timer
   ```

   Confirm HTTPS, a real search, history recording, backup freshness, alerts and certificate renewal. Create a fresh backup and independently restore and verify it. Remove temporary cutover grants after they are no longer needed.

## Rollback and cleanup

Before moving traffic back, pause searches on the new VM, drain requests and stop its history writer. Snapshot and transfer its latest history back to the stopped old service, verify the installed database, then move the IP and resume the old service and backup timer. Moving the IP alone does not copy searches back. If history cannot be verified, keep writes paused while investigating.

Retain both VMs, their disks and deployment artifacts until the new service is healthy and serving traffic and a new backup has been restored and verified. Then retire the old VM and its artifacts deliberately. The helper never deletes a VM or disk. Follow the retention and cleanup rules in the [storage guide](storage.md).
