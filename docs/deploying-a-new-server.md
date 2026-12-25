# Deploy a replacement server

This procedure keeps the existing site serving while a consistent history snapshot is copied to a prepared candidate. Searches committed on the old VM after that snapshot are intentionally not transferred. Moving the reserved IP interrupts requests briefly. If the old VM is later brought back, searches made on the new VM will not be copied back. Do not use this procedure if those losses are unacceptable.

The new deployment, its graph, HTTPS certificate, monitoring and private backups must already be set up and tested. In particular, a candidate reboot must reuse its installed graph. The helper does not create or configure the candidate. Use durable private Terraform state and review any infrastructure plan separately; this repository's cutover helper does not manage Terraform state.

The [GCP deployment guide](../infra/gcp/README.md#preparing-a-deployment) explains how to review the current production Terraform configuration. Prepare replacements separately; do not apply a plan that replaces the active VM.

History transfers require a bucket with fine-grained access, like `sdow-prod`, and `backup_acl_mode = "private"`. Terraform checks the bucket before granting access, so the account running Terraform must be able to view its metadata.

## Prepare

Name each new VM `sdow-prod-YYYYMMDD` using its creation date in UTC. For another VM created the same day, append `-02`, then `-03`, and so on (for example, `sdow-prod-20261225-02`).

1. Make sure the two machines and reserved regional IP are the intended ones. The commands below use placeholders; fill them in from the actual deployment. Never use an unverified IP or destination.
2. Install Python 3 and the Google Cloud CLI on both VMs, and copy `scripts/cutover_history.py` from this repository to each. Set `cutover_read_access = true` on **both** VMs' Terraform modules, review the plans, and apply the temporary read grants. The publisher needs read access as well as permission to create **private** objects. If the bucket is requester-pays, both identities need service usage permission on the billing project. Test access before the maintenance window. Keep history objects private; do not change the public graph downloads.
3. Prepare enough free disk space for a complete uncompressed SQLite snapshot plus the configured reserve on the old VM, and for a complete temporary copy alongside the destination on the new VM. Make the snapshot directory private (`chmod 700`). The snapshot and its cloud objects contain search history.
4. For a new English Wikipedia dump, publish the validated dataset and update its listed total size using the [publishing procedure](building-wikipedia-graph.md#publish-a-dataset). Prepare the new VM with the intended application and dump. When using the Terraform module with different VM configuration, create a separate module instance and leave the active module unchanged; updating shared settings in the active module would replace its VMs. Check its graph, application and HTTPS through a private test route, then stop the candidate's application service. Disable any automation that could start it during installation. The installer requires the named systemd service to be loaded and inactive; it cannot detect other database writers. There must be no other process using the candidate history or its SQLite journal files.

In the `production/` and `example/` roots, pass `-var='cutover_read_access=true'` to both `terraform plan` and `terraform apply` for each VM's configuration. Review the plans to ensure they add only the intended grants; allow time for IAM changes to propagate.

## Snapshot and transfer

On the old VM, while it continues serving, run:

```sh
python3 cutover_history.py snapshot --source /path/to/current/searches.sqlite --directory /path/to/private/snapshots
python3 cutover_history.py publish --manifest /path/to/private/snapshots/history-....json --bucket YOUR_PRIVATE_BACKUP_BUCKET --billing-project YOUR_PROJECT
```

The first command prints the local manifest path; pass that exact path to the second. The second prints a generation-pinned `gs://...#...` manifest URI. Save it: it identifies this specific snapshot. Uploads use unique names, a no-overwrite precondition and an explicitly private object ACL. The existing backup bucket's default ACL may be public, so do not remove that private ACL setting. The uploaded snapshot and manifest are the independent recovery backup; retain them according to your backup policy. Confirm their access policy and that the intended identity can read them. If publication fails, rerun it with the same local manifest; do not take down the old VM.

On the new VM, with the candidate service and all other writers stopped:

```sh
sudo python3 cutover_history.py install --manifest-uri 'gs://BUCKET/cutovers/history-....sqlite.json#GENERATION' --destination /var/lib/sdow/searches.sqlite --service sdow-trial.service --owner sdowtrial --billing-project YOUR_PROJECT
```

Replace the service name, owner and path with the actual deployment values. Add `--replace` only when the destination contains disposable candidate history. The tool retries downloads, pins the object generation, verifies size, SHA-256, SQLite quick check, expected schema and row count, and installs atomically. A failed transfer leaves an existing destination untouched. Record the printed row count and checksum, start the candidate, and verify its health and real searches through the private test route. Do not start the service until installation has completed. Keep the old VM running if anything fails.

After the transfer is verified, set `cutover_read_access = false` on both VMs, review the Terraform plans, and apply them to remove the temporary read grants. For the `production/` and `example/` roots, pass `-var='cutover_read_access=false'` to both commands. Keep access enabled if you need to retry the transfer.

## Switch and retire

Once the candidate, TLS, backups and monitoring are checked, run from an authenticated operator machine with `gcloud` and permission to stop the old VM and manage both VMs' network interfaces:

```sh
python3 scripts/switch_gcp_vm.py --project PROJECT --zone ZONE --old OLD_VM --new NEW_VM --address RESERVED_ADDRESS_NAME --expected-ip RESERVED_IP --candidate-checked --accept-history-gap
```

The helper stops the old VM and moves its reserved external IP to the candidate; requests can fail during the move. It does not delete either VM or disk. If the command fails or its result is uncertain, inspect both VM states and the reserved address, then rerun the same command; it checks the current state and continues where possible. Do not create a second writer by restarting the old VM during this process.

On the new active VM, record the same reserved IPv4 address passed as `--expected-ip` above and enable scheduled backups (candidate VMs leave this timer disabled). At each scheduled run the VM checks that it currently holds this address; a different VM skips the backup and reports a failed scheduled job. A missing or unreadable address or metadata failure makes the scheduled job fail and is reported by the health check:

```sh
echo 'RESERVED_IP' | sudo tee /etc/sdow/active-backup-ip >/dev/null
sudo chmod 600 /etc/sdow/active-backup-ip
sudo systemctl enable --now sdow-backup.timer
```

Check the real HTTPS hostname, a real search, history recording, the enabled backup timer and monitoring after the switch. Once satisfied, delete the old VM and its disk deliberately and remove any temporary test resources. The old boot disk may be auto-deleted with the VM: verify the independent private snapshot first. A stopped VM's disk and retained backups still incur storage charges; check the actual resource inventory and billing. The helper never deletes the old VM for you.
