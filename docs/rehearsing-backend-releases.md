# Rehearse backend releases

This test deliberately interrupts searches and creates synthetic history. Run it only on a disposable staging VM. Never copy user data, production keys, deployment logs or private target files into the repository.

## Set up an isolated host

1. Use an isolated network in `sdow-staging` with only IAP SSH ingress, an expiring `sdow-rehearse-` VM, a dedicated identity and private test storage. Use the same Debian image, machine class and disk size as the target. Give the identity access only to the test artifacts, test backup destination and log writing. Do not give it a service account key.
2. Use the existing [bootstrap](../infra/gcp/startup.sh) with a synthetic packed graph, matching metadata, the original application bundle, empty history enabled, offline search enabled and hostname `lab.invalid`. Set up a private test certificate. Keep the backup timer disabled. Reserve an isolated staging address and write it to `/etc/sdow/active-backup-ip` on the first VM only. Verify the firewall and avoid public DNS or traffic changes.
3. Follow the [release runbook](deploying-backend-code.md) with an isolated target file and synthetic probe. Record the VM ID, dataset file identity, bootstrap download count, free memory and disk. Verify a manual history backup by restoring into a separate SQLite database and checking integrity and row count. Set up a loopback monitor to sample `/ok` during preparation and restarts.
4. Publish the initial release. Adopt the original bundle using `deploy --artifact`, then deploy a compatible reviewed revision. Confirm two different managed releases appear as active and previous. Verify HTTPS and start `sdow-health.service`. The harness expects a nonempty synthetic history of at most 1,000 rows.

## Exercise failures

Remove the disposable staging promotion marker before fault injection. Keep the timer disabled. Transfer only `app_release.py`, `activate_release.py`, `download_artifacts.py`, `release_command.py` and `rehearse_release.py` from `infra/gcp` to a private root-owned directory on the disposable VM over IAP. Run from that directory with the independently verified numeric VM ID.

```sh
sudo python3 rehearse_release.py --disposable-instance-id "$INSTANCE_ID"
```

The harness checks the instance metadata, backup marker, release state and pause condition before injecting failures. It exercises a bad download checksum, a real compiler error in a scratch copy with dependency installation skipped, an incorrect expected path after a real search, a systemd start failure and an interruption immediately before verification. The interruption uses a Python exception. It does not simulate power loss.

The first two cases must leave the serving release alone. Every switch failure must return to the original active release with the same release record, intact earlier history rows, unchanged dataset and bootstrap marker, and a working search. If interrupted, inspect `status` and use the documented recovery procedure before retrying.

## Finish

- Restore the staging marker on the isolated address holder. Run explicit rollback in both directions. Verify the running directory after each change. Restore a new backup independently and compare history.
- Reboot the guest. Confirm `DATASET_REUSED`, no increase in `ARTIFACT_DOWNLOADED` events, unchanged dataset files, expected release, a successful search and HTTPS health. Exercise `bootstrap` and verify that the dedicated override disappears. Roll back to the reviewed upgrade and confirm its digest differs from the bootstrap before testing a stale cutover.
- Start a fresh disposable VM with the same artifacts, a separate private backup bucket and `allow_empty_history = false`. Confirm the service is inactive with no history. Verify that it cannot publish. Follow [candidate initialization](deploying-backend-code.md#restore-a-candidate), confirm it refuses a second initialization and check its isolated backup. Verify that a stale cutover fails before the old VM stops. Run `restore` with both targets and no revision or artifact. Verify the record generation is unchanged. Reboot, check the release, transfer synthetic history and move the staging address using the [replacement procedure](deploying-a-new-server.md). Roll back on the replacement and verify that it selects the shared previous release. Confirm backups restore and earlier rows survive.
- Remove the test instances, disks, temporary access, keys, network and test objects. Verify cleanup. Keep only sanitized measurements and limitations.

Treat small-graph timings as functional evidence. They cannot predict page-cache residency or latency on the live dataset.
