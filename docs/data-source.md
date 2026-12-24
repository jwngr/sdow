# Data source

The graph is built from Wikimedia's page, redirect, link-target and page-link SQL dumps. The build creates an immutable packed graph and a SQLite database of titles and redirects. Search history is stored separately in SQLite.

Use the [packed graph instructions](packed-local.md) to download, verify and build a dated dump. Historical Wikimedia dumps are subject to Wikimedia's retention policy. Older SDOW SQLite exports may also exist in `gs://sdow-prod/dumps/`; they use the retired format and are not inputs to the Rust backend.
