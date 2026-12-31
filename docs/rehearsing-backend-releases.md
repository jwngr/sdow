# Rehearse backend releases

Run this on a disposable VM in `sdow-staging` with synthetic data and private test storage. The rehearsal deliberately interrupts the backend. Keep keys and target files outside Git.

## Connect through IAP

Use an isolated VPC and auto-deleting `sdow-rehearse-*` VMs with separate keyless service accounts. Set `VPC` to the rehearsal network name and `VM_ACCOUNTS` to both service account emails, separated by a comma. Create the rehearsal’s only ingress rule. [Google’s IAP setup guide](https://docs.cloud.google.com/iap/docs/using-tcp-forwarding)

```sh
gcloud compute firewall-rules create "${VPC}-iap-ssh" \
  --project=sdow-staging --network="$VPC" --direction=INGRESS \
  --action=ALLOW --rules=tcp:22 --source-ranges=35.235.240.0/20 \
  --target-service-accounts="$VM_ACCOUNTS"
```

Enable OS Login and guest attributes on the VM with `enable-oslogin=TRUE,enable-guest-attributes=TRUE,block-project-ssh-keys=TRUE`. The operator needs IAP tunnel access and OS Admin Login for `sudo`. For a private VM that needs outbound package downloads, use Cloud NAT.

Set `VM` to the rehearsal VM name, `ZONE` to its zone, and `KEY` to a private local key path reserved for this rehearsal. After the guest finishes booting, run:

```sh
gcloud compute ssh "$VM" --project=sdow-staging --zone="$ZONE" \
  --tunnel-through-iap --strict-host-key-checking=yes \
  --ssh-key-file="$KEY" --ssh-key-expire-after=2h \
  --command='hostname && whoami && sudo -n true'
```

The command should print the rehearsal VM’s hostname and your OS Login username. A successful exit also verifies passwordless sudo. The CLI saves the verified host key in `~/.ssh/google_compute_known_hosts`. If IAP can’t find a newly created VM yet, wait for guest startup and retry. Use the same IAP path for interactive SSH and file transfers.

When running multiple remote commands against the same VM (for example during a rehearsal or cutover), start a persistent IAP tunnel and multiplexed OpenSSH `ControlMaster` instead of paying `gcloud` startup and SSH handshakes on every command:

```sh
python3 scripts/iap_ssh.py start --target /private/target.json
python3 scripts/iap_ssh.py run --target /private/target.json -- 'hostname && whoami'
```

`deploy_gcp_app.py`, `deploy_gcp_dataset.py`, and `switch_gcp_vm.py` automatically reuse an active `iap_ssh.py` session for the matching target and fall back to `gcloud compute ssh` when none is running. Stop the tunnel during cleanup with `python3 scripts/iap_ssh.py stop --target /private/target.json` (or `stop-all`).

## Prepare the release rehearsal

1. Match production’s Debian image, machine class, and disk size. Use a shared private artifact bucket and a separate private backup bucket per VM. Give each VM’s service account read access to the artifacts, write access to its backups, and Cloud Logging access.
2. Bootstrap the first VM with a synthetic packed graph and metadata, a CI bundle with the prebuilt worker, `allow_empty_history = true`, offline search, and hostname `lab.invalid`. Render the [startup script](../infra/gcp/startup.sh.tftpl) using `templatefile()` in the [GCP module](../infra/gcp/main.tf). Wait for `BOOTSTRAP_COMPLETE` and leave the backup timer off. Trust a private test certificate for `lab.invalid` on the VM and install it with `/opt/sdow/deploy/install_tls.sh`.
3. Attach a reserved staging external IP to the first VM and record it in `/etc/sdow/active-backup-ip`. The release tooling checks address ownership. Keep IAP-only ingress throughout and leave public DNS alone.
4. Create a [private release target file](deploying-backend-code.md#prepare) with the VM ID, an offline probe with a known path, and the OS Login username, SSH key, and verified host entry from your IAP connection. Run a synthetic search and start `sdow-backup.service` manually. Restore the backup into a separate SQLite database and check its integrity and row count. Start `sdow-health.service` and verify HTTPS from the VM with `curl --fail --resolve lab.invalid:443:127.0.0.1 https://lab.invalid/ok`.
5. Publish the bootstrap release, adopt its bundle with `deploy --artifact`, then deploy a compatible revision. Check `status` for two distinct managed releases. Keep a loopback `/ok` probe running during activation. The fault harness expects 1–1,000 synthetic history rows.

## Exercise failures

Remove the disposable staging promotion marker before fault injection. Keep the timer disabled. Transfer only `app_release.py`, `activate_release.py`, `download_artifacts.py`, `release_command.py`, `dataset_release.py`, `dataset_stage.py` and `rehearse_release.py` from `infra/gcp` to a private root-owned directory on the disposable VM over IAP. Run from that directory with the independently verified numeric VM ID.

```sh
sudo python3 rehearse_release.py --disposable-instance-id "$INSTANCE_ID"
```

The harness checks the instance metadata, backup marker, release state and pause condition before injecting failures. It exercises a bad download checksum, a scratch release missing its Rust worker, an incorrect expected path after a real search, a systemd start failure and an interruption immediately before verification. The interruption uses a Python exception. It does not simulate power loss.

The first two cases must leave the serving release alone. Every switch failure must return to the original active release with the same release record, intact earlier history rows, unchanged dataset and bootstrap marker, and a working search. If interrupted, inspect `status` and use the documented recovery procedure before retrying.

Check `systemctl show sdow-trial -p NoNewPrivileges -p PrivateTmp -p ProtectHome -p ProtectSystem -p ReadWritePaths` on both VMs. Verify that the API can read the graph, launch the worker, write SQLite history under `/var/lib/sdow`, and reach the services it needs. Confirm the installed worker matches the CI bundle and test rollback without a compiler.

## Verify rollback and the cutover

1. Put the address marker back on the first VM. Roll back twice to verify both directions, then independently restore a fresh backup. Reboot and check `DATASET_REUSED`, unchanged artifact download count, the selected release, and HTTPS. Run `bootstrap` and check that the release override disappears. Roll back to a managed release whose digest differs from the bootstrap.
2. Start a candidate with the same bootstrap artifacts, its own backup bucket, and `allow_empty_history = false`. Use a separate staging external IP during preparation. Confirm the VM boots with no history, `sdow-trial.service` stays inactive, and publication is rejected. Follow [candidate initialization](deploying-backend-code.md#restore-a-candidate). Confirm it rejects a second initialization and verify its disposable backup.
3. Use the [replacement procedure](deploying-a-new-server.md#prepare-the-candidate) to set up the persistent pause and a private rehearsal transfer bucket with public access prevention enforced. Pause both writers and try the switch while the candidate is still on bootstrap. It must refuse the stale release before stopping the first VM or moving the address. Remove `/var/lib/sdow-control/cutover-paused` on both VMs and start `sdow-trial.service` on each. Leave both backup timers off.
4. Run `restore` with both targets. Confirm the shared release record’s object generation is unchanged. Reboot the candidate and check the running release. Pause both writers, transfer the synthetic history, and move the staging address using the replacement procedure. Resume the candidate and verify HTTPS. Roll back on the new address holder and check that it selects the shared previous release. Take a fresh backup after rollback. If that bucket already has a backup from the current UTC minute, wait until the next minute. Restore the backup and confirm the transferred history is present.

## Clean up

Delete the test VMs, disks, reserved address and firewall rule. Remove Cloud NAT and its router if used, then delete the rehearsal network. Remove temporary access, test storage, and the rehearsal’s local SSH key (`$KEY`) and public key (`$KEY.pub`). Verify cleanup and keep only sanitized results.

Treat small-graph timings as functional evidence. They cannot predict page-cache residency or latency on the live dataset.
