# Wikipedia data and search history

## Wikipedia source

The graph is built from Wikimedia SQL dumps: [`page`](https://www.mediawiki.org/wiki/Manual:Page_table), [`redirect`](https://www.mediawiki.org/wiki/Manual:Redirect_table), [`linktarget`](https://www.mediawiki.org/wiki/Manual:Linktarget_table), and [`pagelinks`](https://www.mediawiki.org/wiki/Manual:Pagelinks_table). Only main-namespace (namespace 0) articles and local redirects are used. See [build and search a packed graph](building-wikipedia-graph.md) for download, checksums, disk requirements, and the build procedure.

## Current dataset schema

The schema below describes the [published December 1 dataset](#latest) and new builds. Earlier releases can use a different graph format and a separate redirects table.

A build creates `graph.bin`, `metadata.sqlite`, and `manifest.json`. Check the manifest’s `format` field for the graph version. New v3 builds index forward and reverse links by consecutive internal IDs and store a sorted mapping back to Wikipedia page IDs. Older versions use Wikipedia IDs directly. The metadata database contains:

- `pages` stores the page ID, sanitized title, `is_redirect` flag and nullable `target_id`. The flag and resolved mapping are independent because Wikimedia dumps can disagree. Unresolved redirects have a null target.
- `pages_title_hash_index` stores a signed CRC32 of each UTF-8 title with ASCII letters lowercased. Lookups recheck candidates using SQLite `NOCASE` to handle collisions.
- `unicode_title_keys` indexes non-ASCII titles for Unicode case folding.
- `packed_dataset_info`: the Wikimedia wiki identifier.
- `packed_graph_info`: the graph's ID range (`nodes`), edge count (`edges`), and SHA-256 (`sha256`).
- `packed_source_info`: the dump date, when known. Older datasets do not contain this table.

Deploy the updated backend before switching datasets. It registers the deterministic SQLite function `title_hash` and can still read older metadata with `is_redirect`, a separate `redirects` table and a `NOCASE` index. Keep the original metadata with its graph for rollback. Register `title_hash` before rebuilding the index or running an integrity check manually.

The manifest records the dump date and input checksums as well as graph information. The graph and metadata must come from the same build. To deploy updated data and preserve search history, follow the [dataset deployment procedure](deploying-a-dataset.md).

## Search history schema

The private `searches.sqlite` database stores the source and target page IDs, search duration, degree and path counts, and timestamp. See the [table definition](../sql/createSearchesTable.sql) and [retention policy](storage.md#live-search-history).

## Packed Wikipedia dataset downloads

Use **`latest/`** for the current English Wikipedia graph. Use **`archive/YYYYMMDD/`** to reproduce an older result. Both are public [Requester Pays](https://cloud.google.com/storage/docs/requester-pays) downloads. Sign in to the Google Cloud CLI and replace `YOUR_PROJECT` with a billing-enabled project where you can use services. **Your project pays for downloads.**

Estimated US download costs use [Google Cloud Storage rates](https://cloud.google.com/storage/pricing) of $0.12/GiB for internet transfer from Iowa, plus $0.02/GiB for Coldline retrieval. They exclude request fees, discounts, free allowances and taxes. Copy a `gs://` URL into the Google Cloud CLI or click it to open Google Cloud Console.

### Latest

The **December 1, 2026** packed release uses Standard storage. Download all four files together.

| Item | Download URL | File size | Estimated US download cost |
| --- | --- | ---: | ---: |
| Wikipedia link graph | [gs://sdow-prod-datasets/latest/graph.bin.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/latest/graph.bin.gz) | 2.38 GB | $0.27 |
| Article titles and redirects | [gs://sdow-prod-datasets/latest/metadata.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/latest/metadata.sqlite.gz) | 0.57 GB | $0.06 |
| Dataset manifest and source information | [gs://sdow-prod-datasets/latest/manifest.json](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/latest/manifest.json) | &lt;0.01 GB | &lt;$0.01 |
| SHA-256 checksums for verifying downloads | [gs://sdow-prod-datasets/latest/SHA256SUMS](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/latest/SHA256SUMS) | &lt;0.01 GB | &lt;$0.01 |
| **Total** | | **2.95 GB** | **$0.33** |

The total uses unrounded file sizes, so rounded costs may differ by a cent.

```sh
mkdir dataset && cd dataset
gcloud storage cp --billing-project=YOUR_PROJECT 'gs://sdow-prod-datasets/latest/*' .
gzip -d graph.bin.gz metadata.sqlite.gz
shasum -a 256 -c SHA256SUMS
```

Keep the graph and metadata together. Check the dump date in `manifest.json`. The current checksums also cover the manifest. The archived December 2026 v1 checksums cover only the data files; for that release, also compare `graph_sha256` in the manifest with the graph hash in `SHA256SUMS`. A publication replaces files one at a time. If any file is missing or a checksum fails, retry the whole download in a fresh directory before [running the graph](building-wikipedia-graph.md).

### All releases

Each new packed release replaces `latest/`. Previous packed releases move to `archive/YYYYMMDD/` and use the same checksum procedure. When a date already contains a different packed graph format, the additional release is stored under `archive/YYYYMMDD/<format>/`. The 37 historical SQLite exports use the [older schema](#historical-sdow-sqlite-schema). All archived files are available immediately from Coldline storage.

<details>
<summary>Browse all 39 releases, newest first</summary>

| Dump date | Download URL | Compressed size | Estimated US download cost |
| --- | --- | ---: | ---: |
| December 1, 2026, v3 ([latest](#latest)) | [gs://sdow-prod-datasets/latest/](https://console.cloud.google.com/storage/browser/sdow-prod-datasets/latest/) | 2.95 GB | $0.33 |
| December 1, 2026, v1 | [gs://sdow-prod-datasets/archive/20261201/](https://console.cloud.google.com/storage/browser/sdow-prod-datasets/archive/20261201/) | 4.58 GB | $0.60 |
| December 20, 2023 | [gs://sdow-prod-datasets/archive/20231220/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20231220/sdow.sqlite.gz) | 4.07 GB | $0.53 |
| January 1, 2021 | [gs://sdow-prod-datasets/archive/20210101/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20210101/sdow.sqlite.gz) | 3.92 GB | $0.51 |
| December 1, 2020 | [gs://sdow-prod-datasets/archive/20201201/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20201201/sdow.sqlite.gz) | 3.89 GB | $0.51 |
| November 1, 2020 | [gs://sdow-prod-datasets/archive/20201101/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20201101/sdow.sqlite.gz) | 3.87 GB | $0.50 |
| October 1, 2020 | [gs://sdow-prod-datasets/archive/20201001/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20201001/sdow.sqlite.gz) | 3.85 GB | $0.50 |
| September 1, 2020 | [gs://sdow-prod-datasets/archive/20200901/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20200901/sdow.sqlite.gz) | 3.83 GB | $0.50 |
| August 1, 2020 | [gs://sdow-prod-datasets/archive/20200801/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20200801/sdow.sqlite.gz) | 3.81 GB | $0.50 |
| July 1, 2020 | [gs://sdow-prod-datasets/archive/20200701/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20200701/sdow.sqlite.gz) | 3.78 GB | $0.49 |
| June 1, 2020 | [gs://sdow-prod-datasets/archive/20200601/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20200601/sdow.sqlite.gz) | 3.76 GB | $0.49 |
| May 1, 2020 | [gs://sdow-prod-datasets/archive/20200501/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20200501/sdow.sqlite.gz) | 3.72 GB | $0.49 |
| April 1, 2020 | [gs://sdow-prod-datasets/archive/20200401/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20200401/sdow.sqlite.gz) | 3.69 GB | $0.48 |
| March 1, 2020 | [gs://sdow-prod-datasets/archive/20200301/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20200301/sdow.sqlite.gz) | 3.66 GB | $0.48 |
| February 1, 2020 | [gs://sdow-prod-datasets/archive/20200201/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20200201/sdow.sqlite.gz) | 3.65 GB | $0.48 |
| January 1, 2020 | [gs://sdow-prod-datasets/archive/20200101/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20200101/sdow.sqlite.gz) | 3.63 GB | $0.47 |
| December 1, 2019 | [gs://sdow-prod-datasets/archive/20191201/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20191201/sdow.sqlite.gz) | 3.61 GB | $0.47 |
| November 1, 2019 | [gs://sdow-prod-datasets/archive/20191101/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20191101/sdow.sqlite.gz) | 3.59 GB | $0.47 |
| October 1, 2019 | [gs://sdow-prod-datasets/archive/20191001/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20191001/sdow.sqlite.gz) | 3.57 GB | $0.47 |
| September 1, 2019 | [gs://sdow-prod-datasets/archive/20190901/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20190901/sdow.sqlite.gz) | 3.55 GB | $0.46 |
| August 1, 2019 | [gs://sdow-prod-datasets/archive/20190801/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20190801/sdow.sqlite.gz) | 3.53 GB | $0.46 |
| July 1, 2019 | [gs://sdow-prod-datasets/archive/20190701/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20190701/sdow.sqlite.gz) | 3.50 GB | $0.46 |
| June 1, 2019 | [gs://sdow-prod-datasets/archive/20190601/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20190601/sdow.sqlite.gz) | 3.49 GB | $0.45 |
| May 1, 2019 | [gs://sdow-prod-datasets/archive/20190501/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20190501/sdow.sqlite.gz) | 3.47 GB | $0.45 |
| April 1, 2019 | [gs://sdow-prod-datasets/archive/20190401/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20190401/sdow.sqlite.gz) | 3.45 GB | $0.45 |
| March 1, 2019 | [gs://sdow-prod-datasets/archive/20190301/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20190301/sdow.sqlite.gz) | 3.48 GB | $0.45 |
| February 1, 2019 | [gs://sdow-prod-datasets/archive/20190201/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20190201/sdow.sqlite.gz) | 3.47 GB | $0.45 |
| January 1, 2019 | [gs://sdow-prod-datasets/archive/20190101/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20190101/sdow.sqlite.gz) | 3.45 GB | $0.45 |
| December 1, 2018 | [gs://sdow-prod-datasets/archive/20181201/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20181201/sdow.sqlite.gz) | 3.42 GB | $0.45 |
| November 1, 2018 | [gs://sdow-prod-datasets/archive/20181101/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20181101/sdow.sqlite.gz) | 3.41 GB | $0.44 |
| October 1, 2018 | [gs://sdow-prod-datasets/archive/20181001/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20181001/sdow.sqlite.gz) | 3.39 GB | $0.44 |
| September 1, 2018 | [gs://sdow-prod-datasets/archive/20180901/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20180901/sdow.sqlite.gz) | 3.37 GB | $0.44 |
| August 1, 2018 | [gs://sdow-prod-datasets/archive/20180801/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20180801/sdow.sqlite.gz) | 3.35 GB | $0.44 |
| July 1, 2018 | [gs://sdow-prod-datasets/archive/20180701/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20180701/sdow.sqlite.gz) | 3.33 GB | $0.43 |
| June 1, 2018 | [gs://sdow-prod-datasets/archive/20180601/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20180601/sdow.sqlite.gz) | 3.31 GB | $0.43 |
| May 1, 2018 | [gs://sdow-prod-datasets/archive/20180501/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20180501/sdow.sqlite.gz) | 3.29 GB | $0.43 |
| April 1, 2018 | [gs://sdow-prod-datasets/archive/20180401/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20180401/sdow.sqlite.gz) | 3.27 GB | $0.43 |
| March 1, 2018 | [gs://sdow-prod-datasets/archive/20180301/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20180301/sdow.sqlite.gz) | 3.23 GB | $0.42 |
| February 1, 2018 | [gs://sdow-prod-datasets/archive/20180201/sdow.sqlite.gz](https://console.cloud.google.com/storage/browser/_details/sdow-prod-datasets/archive/20180201/sdow.sqlite.gz) | 3.21 GB | $0.42 |

</details>

## Historical SDOW SQLite downloads

To download the December 20, 2023 export and check its integrity, run the following in a new directory. For another date, substitute its URL from [all releases](#all-releases). Some archive directories also contain a build report (`output.txt`).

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
