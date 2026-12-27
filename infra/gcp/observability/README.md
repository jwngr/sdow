# Search performance monitoring

The `SDOW search performance` dashboard in `sdow-prod` displays five-minute p50 and p95 estimates for title lookup, Rust worker queue wait, worker execution (including IPC, response decoding, and any worker startup or cleanup), Wikipedia details, and total server-side request time. Total includes response creation and the history write, and response compression, but excludes network transmission. Log-based metric distributions use exponential buckets, so percentiles are estimates. Stage timings are emitted only when the stage runs; errors still emit an outcome and total. Source-equals-target searches skip the worker and have no queue or worker measurement.

The application emits one `search_timing` Cloud Logging event per `/paths` POST, without titles, page IDs, or request metadata. Search events include the HTTP status, `success`, `no_path`, or `error` outcome, and the number of paths and unique result pages. Older releases also recorded the number of Wikipedia API batches attempted. Filter `jsonPayload.event="search_timing"` in Logs Explorer to examine those fields. The event does not measure page faults or directly identify cache hits.

The JSON files define project-scoped log-based distribution metrics and the dashboard. The metrics are forward-looking: they do not backfill existing logs. They and the dashboard can be created before deploying the instrumented backend; charts will remain empty until it runs and metrics are ingested. The production dashboard is [SDOW search performance](https://console.cloud.google.com/monitoring/dashboards/custom/d107e321-3980-47ac-8e4a-44ee0133bdf1?project=sdow-prod).

To create the definitions in `sdow-prod` if they do not already exist, from the repository root:

```sh
for field in title_lookup_ms worker_queue_ms graph_search_ms wikipedia_details_ms total_ms; do
  gcloud logging metrics create "sdow_search_${field}" --project=sdow-prod \
    --config-from-file="infra/gcp/observability/${field}.json"
done
gcloud monitoring dashboards create --project=sdow-prod \
  --config-from-file=infra/gcp/observability/dashboard.json
```

The paths-first API logs local result title lookup time as `page_titles_ms`. The existing Wikipedia details charts describe older builds that enriched results inside the search request.

These are explicit operator-managed resources, independent of the VM Terraform module. Use `gcloud logging metrics update` or `gcloud monitoring dashboards update` to update an existing resource, and inspect the current remote definition before changing it. Avoid creating a second dashboard for routine updates.
