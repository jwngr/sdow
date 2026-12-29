# Deploy a Wikipedia dataset on the existing VM

Use this for a reviewed, compatible graph and metadata pair. The service restarts briefly. The VM, IP, application release, bootstrap files and history database stay in place. For incompatible readers, deploy compatible [backend releases](deploying-backend-code.md) first or use a [replacement VM](deploying-a-new-server.md).

## Prepare

1. Follow the [backend prerequisites](deploying-backend-code.md#prepare), including the private target file, verified SSH host key, published application record and independently restored fresh backup. Keep the target's original bootstrap digests and probe. Use the current deployment tooling for all subsequent app and VM operations.
2. [Build and rehearse](building-wikipedia-graph.md) one trusted dataset. Confirm the dump date, sources, checksums, format and counts. Test both active and rollback applications against it in staging. Choose a short public search from the new dataset and save its expected Wikipedia IDs in a private JSON file, for example `{"source":"Delta","target":"Extra","path":[1,2,3,4]}`. Probes insert real history rows.
3. Check `df -h /opt/sdow` and `sudo du -sh /opt/sdow/data /opt/sdow/datasets/*` on the VM. Allow space for the full uncompressed pair **in addition to** bootstrap, active and previous files, history backups and a 2 GiB download reserve. Allow memory for another worker during preflight. Concurrent app deployments and cutovers share the same locks.
4. Upload only the two gzip files to a new, immutable prefix in the target's private deployment bucket. Use a unique build ID for each new pair. When reusing an installed pair, specify its original verified prefix. Keep the manifest and trusted checksums with the release records. Public dataset publication is separate.

```sh
set -eu
target=/private/active.json
probe=/private/new-probe.json
data=/path/to/closed-build
bucket=YOUR_DEPLOYMENT_BUCKET
prefix=datasets/YYYYMMDD/BUILD_ID
tmp=$(mktemp -d)
for name in graph.bin metadata.sqlite; do
  gzip -n -6 -c "$data/$name" > "$tmp/$name.gz"
done
gcloud storage cp --if-generation-match=0 "$tmp/graph.bin.gz" "$tmp/metadata.sqlite.gz" "gs://$bucket/$prefix/"
graph=$(python3 -c 'import hashlib,sys; print(hashlib.file_digest(open(sys.argv[1],"rb"),"sha256").hexdigest())' "$data/graph.bin")
metadata=$(python3 -c 'import hashlib,sys; print(hashlib.file_digest(open(sys.argv[1],"rb"),"sha256").hexdigest())' "$data/metadata.sqlite")
python3 scripts/deploy_gcp_dataset.py status --target "$target"
python3 scripts/deploy_gcp_dataset.py deploy --target "$target" --prefix "$prefix" \
  --graph-sha256 "$graph" --metadata-sha256 "$metadata" --probe "$probe"
```

The digests cover uncompressed bytes. The VM streams both files into a new directory, checks the hashes and runs the installed application and Rust worker offline as the service user with disposable history. The offline check uses the service’s worker and pool memory limits. The metadata must contain the graph's SHA-256. A separate systemd drop-in selects the entire pair via `SDOW_DATA_DIR`. The tool restarts the service and checks the running data directory, health, expected path and history write before committing the selection. Verify HTTPS, search, history and backups. [Update website facts](building-wikipedia-graph.md#update-the-website) after a successful rollout.

## Recovery and retention

- After any failure or SSH interruption, run `status`. If the selection changed while acquiring the deployment lock, review it before retrying. Check `active`, `previous`, `pending` and the running directory. Bootstrap uses `/opt/sdow/data`. Other installations use `/opt/sdow/datasets/ID/data`. Inspect `journalctl -u sdow-trial` and follow [lock recovery](deploying-backend-code.md) if needed.
- A failed switch attempts to restore the prior selection. If `pending` remains, run `python3 scripts/deploy_gcp_dataset.py recover --target "$target"` to restart and verify the last committed selection. A reboot alone does not resolve a pending operation.
- To switch back after a completed deployment, run `python3 scripts/deploy_gcp_dataset.py rollback --target "$target"`. This verifies the retained pair against the installed app and swaps active and previous. App rollback leaves data selected independently.
- A hard interruption during download can leave an `sdow-download-…` directory directly under `/opt/sdow/datasets/` before any pending activation is recorded. Cleanup is manual. Check status, then take `sudo flock --nonblock /run/sdow-bootstrap.lock /bin/bash` on the VM. While holding the lock, confirm the exact directory is root-owned, is not a symlink, contains only abandoned staging files and has no open handles. Remove only that reviewed directory by its full path, never a wildcard. Exit the shell and recheck free space before retrying.
- Keep `/opt/sdow/.ready`, `/opt/sdow/data`, both selected datasets, any pending installation and their recovery artifacts. No automatic pruning occurs. Before removing an obsolete installation, exclude concurrent releases, take the bootstrap lock as in [release cleanup](deploying-backend-code.md#reclaim-disk-space-manually), check `/var/lib/sdow-control/dataset.json`, the systemd drop-in and running process, and remove only the specific unused ID directory. Never remove history.
- The selection is local to this disk. Keep a copy of the successful status output, probe and artifact prefix off the VM. For a replacement, provision the candidate with the selected pair as its bootstrap dataset and use its probe. The [switch procedure](deploying-a-new-server.md) checks both selected digests even after rollback to bootstrap.
