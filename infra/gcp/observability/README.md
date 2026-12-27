# Search performance monitoring

The `SDOW search performance` dashboard shows p50 and p95 server-side search latency. The search stages cover input title lookup, Rust worker queue, graph search and local result titles. Total includes the history write and response compression. Source-equals-target searches skip the worker. Each stacked stage uses its own percentile, so the stack does not show the percentile of total latency.

The Wikipedia charts show batch latency and the number of attempted batches in five-minute windows. The backend emits a `wikipedia_details_timing` event for each `POST /details` that reaches Flask, with its outcome and elapsed time. `wikipedia_batches` is one when that request attempts a Wikipedia call and zero when it makes no call, such as in offline mode or during cooldown. `wikipedia_details_ms` measures the upstream attempt. The `search_timing` event describes `POST /paths`. Neither event includes article titles, IDs or request metadata.

The JSON files define project-scoped log-based metrics and the dashboard. The metrics are forward-looking: they do not backfill existing logs. They and the dashboard can be created before deploying the instrumented backend; charts will remain empty until it runs and metrics are ingested. The production dashboard is [SDOW search performance](https://console.cloud.google.com/monitoring/dashboards/custom/d107e321-3980-47ac-8e4a-44ee0133bdf1?project=sdow-prod).

To create the definitions in `sdow-prod` if they do not already exist, from the repository root:

```sh
for field in title_lookup_ms worker_queue_ms graph_search_ms page_titles_ms total_ms; do
  gcloud logging metrics create "sdow_search_${field}" --project=sdow-prod \
    --config-from-file="infra/gcp/observability/${field}.json"
done
for field in wikipedia_details_ms wikipedia_batches; do
  gcloud logging metrics create "sdow_${field}" --project=sdow-prod \
    --config-from-file="infra/gcp/observability/${field}.json"
done
gcloud monitoring dashboards create --project=sdow-prod \
  --config-from-file=infra/gcp/observability/dashboard.json
```

These are explicit operator-managed resources, independent of the VM Terraform module. Use `gcloud logging metrics update` or `gcloud monitoring dashboards update` to update an existing resource, and inspect the current remote definition before changing it. Avoid creating a second dashboard for routine updates.
