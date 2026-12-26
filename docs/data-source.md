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

The current packed graph and metadata are published in `gs://sdow-prod-datasets/dumps/`.

<details>
  <summary>2026-12-01 (4.58 GB)</summary>

| File | Size |
| --- | ---: |
| [`graph.bin.gz`](https://storage.cloud.google.com/sdow-prod-datasets/dumps/20261201/graph.bin.gz) | 3.89 GB |
| [`metadata.sqlite.gz`](https://storage.cloud.google.com/sdow-prod-datasets/dumps/20261201/metadata.sqlite.gz) | 0.69 GB |
| [`manifest.json`](https://storage.cloud.google.com/sdow-prod-datasets/dumps/20261201/manifest.json) | 0.57 KB |
| [`SHA256SUMS`](https://storage.cloud.google.com/sdow-prod-datasets/dumps/20261201/SHA256SUMS) | 0.16 KB |

</details>

Download all four files with an authorized billing project, decompress the graph and metadata, and verify their checksums:

```sh
gcloud storage cp --billing-project=YOUR_PROJECT 'gs://sdow-prod-datasets/dumps/20261201/*' /path/to/dataset/
cd /path/to/dataset
gzip -d graph.bin.gz metadata.sqlite.gz
shasum -a 256 -c SHA256SUMS
```

The packed graph and its metadata must be kept together. See [build and search a packed graph](building-wikipedia-graph.md) for how to publish future datasets and run them locally.

## Historical SDOW SQLite downloads

Earlier SDOW datasets are available as compressed SQLite exports in the requester-pays bucket `gs://sdow-prod-datasets/dumps/`. They are historical artifacts, not inputs to the current Rust backend. To download one, use a GCP project authorized for requester-pays billing:

```sh
gcloud storage cp --billing-project=YOUR_PROJECT gs://sdow-prod-datasets/dumps/YYYYMMDD/sdow.sqlite.gz .
gzip -d sdow.sqlite.gz
```

The following is the previously published archive list; object availability and sizes may have changed. GCS network and requester-pays charges can apply.

<details>
  <summary>
    Here is a list of historical Six Degrees of Wikipedia SQLite databases currently
    available for download:
  </summary>

- `gs://sdow-prod-datasets/dumps/20180201/sdow.sqlite.gz` (2.99 GB)
- `gs://sdow-prod-datasets/dumps/20180301/sdow.sqlite.gz` (3.01 GB)
- `gs://sdow-prod-datasets/dumps/20180401/sdow.sqlite.gz` (3.04 GB)
- `gs://sdow-prod-datasets/dumps/20180501/sdow.sqlite.gz` (3.06 GB)
- `gs://sdow-prod-datasets/dumps/20180601/sdow.sqlite.gz` (3.08 GB)
- `gs://sdow-prod-datasets/dumps/20180701/sdow.sqlite.gz` (3.10 GB)
- `gs://sdow-prod-datasets/dumps/20180801/sdow.sqlite.gz` (3.12 GB)
- `gs://sdow-prod-datasets/dumps/20180901/sdow.sqlite.gz` (3.14 GB)
- `gs://sdow-prod-datasets/dumps/20181001/sdow.sqlite.gz` (3.15 GB)
- `gs://sdow-prod-datasets/dumps/20181101/sdow.sqlite.gz` (3.17 GB)
- `gs://sdow-prod-datasets/dumps/20181201/sdow.sqlite.gz` (3.19 GB)
- `gs://sdow-prod-datasets/dumps/20190101/sdow.sqlite.gz` (3.21 GB)
- `gs://sdow-prod-datasets/dumps/20190201/sdow.sqlite.gz` (3.23 GB)
- `gs://sdow-prod-datasets/dumps/20190301/sdow.sqlite.gz` (3.24 GB)
- `gs://sdow-prod-datasets/dumps/20190401/sdow.sqlite.gz` (3.21 GB)
- `gs://sdow-prod-datasets/dumps/20190501/sdow.sqlite.gz` (3.23 GB)
- `gs://sdow-prod-datasets/dumps/20190601/sdow.sqlite.gz` (3.25 GB)
- `gs://sdow-prod-datasets/dumps/20190701/sdow.sqlite.gz` (3.26 GB)
- `gs://sdow-prod-datasets/dumps/20190801/sdow.sqlite.gz` (3.28 GB)
- `gs://sdow-prod-datasets/dumps/20190901/sdow.sqlite.gz` (3.31 GB)
- `gs://sdow-prod-datasets/dumps/20191001/sdow.sqlite.gz` (3.33 GB)
- `gs://sdow-prod-datasets/dumps/20191101/sdow.sqlite.gz` (3.35 GB)
- `gs://sdow-prod-datasets/dumps/20191201/sdow.sqlite.gz` (3.36 GB)
- `gs://sdow-prod-datasets/dumps/20200101/sdow.sqlite.gz` (3.38 GB)
- `gs://sdow-prod-datasets/dumps/20200201/sdow.sqlite.gz` (3.40 GB)
- `gs://sdow-prod-datasets/dumps/20200301/sdow.sqlite.gz` (3.41 GB)
- `gs://sdow-prod-datasets/dumps/20200401/sdow.sqlite.gz` (3.44 GB)
- `gs://sdow-prod-datasets/dumps/20200501/sdow.sqlite.gz` (3.47 GB)
- `gs://sdow-prod-datasets/dumps/20200601/sdow.sqlite.gz` (3.50 GB)
- `gs://sdow-prod-datasets/dumps/20200701/sdow.sqlite.gz` (3.53 GB)
- `gs://sdow-prod-datasets/dumps/20200801/sdow.sqlite.gz` (3.56 GB)
- `gs://sdow-prod-datasets/dumps/20200801/sdow.sqlite.gz` (3.59 GB)
- `gs://sdow-prod-datasets/dumps/20200901/sdow.sqlite.gz` (3.6 GB)
- `gs://sdow-prod-datasets/dumps/20201001/sdow.sqlite.gz` (3.6 GB)
- `gs://sdow-prod-datasets/dumps/20201101/sdow.sqlite.gz` (3.6 GB)
- `gs://sdow-prod-datasets/dumps/20201201/sdow.sqlite.gz` (3.6 GB)
- `gs://sdow-prod-datasets/dumps/20210101/sdow.sqlite.gz` (3.6 GB)
- Data missing from Feb 2021 - Nov 2023
- `gs://sdow-prod-datasets/dumps/20231220/sdow.sqlite.gz` (4.3 GB)
</details>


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
