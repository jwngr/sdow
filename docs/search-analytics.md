# Search analytics

The production website reports `web.search` to Run Beacon's
`web:www.sixdegreesofwikipedia.com` project after the result or error is
rendered. Attributes are `outcome`, `durationMs`, and, when known,
`datasetDate`, `degrees`, `pathsReturned`, or `failureReason`. Event attributes
do not include page titles, IDs, URLs, or browser context; the collector adds
the registered host. Canceled searches are not reported.
Delivery is best effort and should not be used as a complete search count.

`results_shown` records the shortest path length and number of paths returned;
`no_path` records zero paths; `error` records a categorized failure reason.
HTTP 502 and 503 are classified as service unavailable, including responses from the
proxy's concurrency or backend resource limits; HTTP 429 represents rate
limiting. Network failures do not establish whether the service was down: an
unavailable server can also prevent the CORS preflight from succeeding. The
client recognizes HTTP 504 as a timeout; it does not currently impose its own
timeout, and worker deadlines returned as HTTP 503 remain service unavailable.
The nginx gateway and timeout handlers in this change require the
[replacement VM procedure](deploying-a-new-server.md); the ordinary
[backend deploy](deploying-backend-code.md) does not update nginx. Until the
new nginx configuration is deployed, its 502 and 504 responses can also appear
as network errors because they lack CORS headers.

The API returns the dataset's dump date when the deployed metadata contains it
or a graph-matched manifest is installed. Newly built datasets include the date
in metadata. Older datasets may omit it; missing dates are omitted from the
event rather than inferred from the site or an unrelated release.
