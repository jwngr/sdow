# Move the public Wikipedia downloads

This is a one-time operation on the public dataset bucket. Pause dataset publication until cleanup finishes. Do not run it on a deployment, history or Terraform state bucket. The API and the VM need no changes.

Install `scripts/requirements-datasets.txt` in a virtual environment and sign in to the Google Cloud CLI. Use an authorized billing project for Requester Pays. Test with synthetic files in a dedicated staging bucket first. Review the storage Terraform plan separately. Only Standard objects under `archive/` should transition to Coldline. Reject unrelated changes and any bucket replacement.

## Copy and verify

Use a new private inventory file outside the repository. Keep it until cleanup is complete. Replace the example values before running these commands.

```sh
bucket=YOUR_DATASET_BUCKET
billing=YOUR_BILLING_PROJECT
inventory=/private/path/inventory.json
migrate() {
  python scripts/migrate_wikipedia_datasets.py --bucket "$bucket" \
    --billing-project "$billing" --inventory "$inventory" "$@"
}
migrate plan
```

The plan reads metadata and writes only the local inventory. Review each source, generation, size, CRC32C and destination. Expect 37 historical SQLite exports, 36 reports and four files from the December 2026 packed release. Stop on missing or unexpected files. Preserve the existing reports alongside their exports.

```sh
migrate copy
migrate verify
```

The server-side copies use source generation checks and create-only destinations. Retry with the same inventory after an interruption. Identical copies are reusable. A mismatch needs investigation. Keep `dumps/` available until every destination has the expected size, CRC32C and storage class, the latest download passes its decompressed checksums and a historical download passes gzip and SQLite integrity checks. Verify access with a separate billed reader. Coldline retrieval and network fees may apply.

## Retire legacy paths

Switch the docs and publishing command after verification. Keep the original paths for at least 24 hours and get explicit approval before cleanup. Until then, rollback means using the original paths again. Leave verified copies in place while investigating.

```sh
migrate verify
migrate cleanup --confirm-cleanup
```

Cleanup checks every destination before deleting any source. It rechecks each copy and deletes only the corresponding original generation. If interrupted, rerun cleanup with the same inventory. Never use a recursive bucket deletion. Confirm `dumps/` is empty and the new downloads still work. Old links will break. To recover them, copy verified objects back to their original names with create-only preconditions or restore the recorded generations during the bucket's soft-delete window. Resume publishing only after the migration is complete.
