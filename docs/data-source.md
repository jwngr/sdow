# Wikipedia data and search history

## Wikipedia source

The graph is built from Wikimedia SQL dumps: [`page`](https://www.mediawiki.org/wiki/Manual:Page_table), [`redirect`](https://www.mediawiki.org/wiki/Manual:Redirect_table), [`linktarget`](https://www.mediawiki.org/wiki/Manual:Linktarget_table), and [`pagelinks`](https://www.mediawiki.org/wiki/Manual:Pagelinks_table). Only main-namespace (namespace 0) articles and local redirects are used. See [build and search a packed graph](building-wikipedia-graph.md) for download, checksums, disk requirements, and the build procedure.

## Current dataset schema

A build creates `graph.bin`, `metadata.sqlite`, and `manifest.json`. The graph contains forward and reverse adjacency arrays indexed by Wikipedia page ID. The metadata database contains:

- `pages`: `id`, sanitized `title`, and `is_redirect` (0 or 1).
- `redirects`: `source_id` and resolved local `target_id`; excluded interwiki redirects have no resolved entry.
- `packed_dataset_info`: the Wikimedia wiki identifier.
- `packed_graph_info`: the graph's ID range (`nodes`), edge count (`edges`), and SHA-256 (`sha256`).

The manifest records the dump date and input checksums as well as graph information. The graph and metadata must come from the same build. To deploy updated data and preserve search history, follow [deploying a replacement server](deploying-a-new-server.md).

## Search history schema

Search history is private and stored separately in `searches.sqlite`. The `searches` table records `source_id`, `target_id`, `duration` in seconds, `degrees_count`, `paths_count`, and timestamp `t`. Its schema is defined in [`sql/createSearchesTable.sql`](../sql/createSearchesTable.sql). Paths themselves are not stored in the current schema. Keep this database and its backups private.

## Packed Wikipedia dataset downloads

Use **`latest/`** for the current English Wikipedia graph. Use **`archive/YYYYMMDD/`** to reproduce an older result. Both are public [Requester Pays](https://cloud.google.com/storage/docs/requester-pays) downloads. Sign in to the Google Cloud CLI and replace `YOUR_PROJECT` with a billing-enabled project where you can use services. **Your project pays for downloads.**

| Download | Storage | Example compressed size | Estimated US internet download |
| --- | --- | ---: | ---: |
| Latest packed graph and metadata (2026-12-01) | Standard | 4.58 GB (4.27 GiB) | $0.51 |
| Archived SQLite export (2018-02-01) | Coldline | 3.21 GB (2.99 GiB) | $0.42 |
| Archived SQLite export (2023-12-20) | Coldline | 4.07 GB (3.80 GiB) | $0.53 |

These USD examples assume $0.12/GiB for internet transfer from Iowa to a US destination, plus $0.02/GiB for Coldline retrieval. They exclude small request fees, discounts, free allowances and taxes. Destination, file size and [Google Cloud Storage rates](https://cloud.google.com/storage/pricing) affect your bill. Coldline files are available immediately.

### Latest

Download into a new directory. The December 2026 release includes `graph.bin.gz` (3.89 GB), `metadata.sqlite.gz` (0.69 GB), `manifest.json` and `SHA256SUMS`.

```sh
mkdir dataset && cd dataset
gcloud storage cp --billing-project=YOUR_PROJECT 'gs://sdow-prod-datasets/latest/*' .
gzip -d graph.bin.gz metadata.sqlite.gz
shasum -a 256 -c SHA256SUMS
```

Keep the graph and metadata together. Check the dump date in `manifest.json`. The December 2026 checksums cover only the two data files, so also compare `graph_sha256` in its manifest with the graph hash in `SHA256SUMS`. New releases checksum the manifest too. A publication replaces files one at a time. If any file is missing or a checksum fails, retry the whole download in a fresh directory before [running the graph](building-wikipedia-graph.md).

### Archive

Each superseded packed release moves to `archive/YYYYMMDD/` under its original dump date. For a packed release, substitute that prefix for `latest/` above and use the same checksum procedure.

## Historical SDOW SQLite downloads

The 37 earlier exports cover the first of every month from **2018-02-01 through 2021-01-01**, plus **2023-12-20**. These use the older SQLite schema below. Some directories also contain a build report (`output.txt`). For example, to download the last SQLite export and check its integrity, run the following in a new directory.

```sh
gcloud storage cp --billing-project=YOUR_PROJECT gs://sdow-prod-datasets/archive/20231220/sdow.sqlite.gz .
gzip -d sdow.sqlite.gz
sqlite3 -readonly sdow.sqlite 'PRAGMA integrity_check;'
```

## Historical SDOW SQLite schema

The historical `sdow.sqlite` exports contain the following tables. The current Rust backend uses the packed graph and metadata schema above instead.

1.  `pages` - Page information for all pages.
    1.  `id` - Page ID.
    2.  `title` - [Sanitized page title](https://www.mediawiki.org/wiki/Manual:Page_title).
    3.  `is_redirect` - Whether or not the page is a redirect (`1` means it is a redirect; `0` means
        it is not)
2.  `links` - Outgoing and incoming links for each non-redirect page.
    1.  `id` - The page ID of the source page, the page that contains the link.
    2.  `outgoing_links_count` - The number of pages to which this page links to.
    3.  `incoming_links_count` - The number of pages which link to this page.
    4.  `outgoing_links` - A `|`-separated list of page IDs to which this page links.
    5.  `incoming_links` - A `|`-separated list of page IDs which link to this page.
3.  `redirects` - Source and target page IDs for all redirects.
    1.  `source_id` - The page ID of the source page, the page that redirects to another page.
    2.  `target_id` - The page ID of the target page, to which the redirect page redirects.
