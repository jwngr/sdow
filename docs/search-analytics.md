# Search analytics

The production website reports `web.search` to Run Beacon's
`web:www.sixdegreesofwikipedia.com` project after the result or error is
rendered. Attributes are `outcome`, `durationMs`, and, when known,
`datasetDate`, `degrees`, `pathsReturned`, or `failureReason`. No page titles,
IDs, URLs, or browser context are sent. Canceled searches are not reported.
Delivery is best effort and should not be used as a complete search count.

`results_shown` records the shortest path length and number of paths returned;
`no_path` records zero paths; `error` records a categorized failure reason.
An HTTP 503 is classified as service unavailable, including responses from the
proxy's concurrency or rate limits. Network failures do not establish whether
the service was down. The client recognizes HTTP 504 as a timeout; it does not
currently impose its own timeout.

The API returns the dataset's dump date when the deployed metadata contains it
or a graph-matched manifest is installed. Newly built datasets include the date
in metadata. Older datasets may omit it; missing dates are omitted from the
event rather than inferred from the site or an unrelated release.
