# Build and search a packed Wikipedia graph

The packed backend keeps the graph in memory-mapped files and uses a supervised Rust worker to find all shortest paths. Each dataset consists of an immutable `graph.bin` and matching `metadata.sqlite`; publish a new directory rather than editing a live graph. Search history remains in a separate SQLite database.

New builds use `sdow-packed-v3`. Deploy the Python reader and Rust worker together before switching to v3 data. Both readers also accept v2 graphs and both v1 offset widths.
For compatible updates, use the [dataset deployer](deploying-a-dataset.md). For a [replacement server](deploying-a-new-server.md), keep the previous VM and its matching dataset for rollback. An application rollback alone leaves the graph and metadata in place, so use it only if the previous release supports both formats on the serving VM.

### Packed graph layout

All fixed-width integers are little-endian. The file starts with four zero bytes, ASCII `SDW3`, then three u32s giving the external ID range, edge count and active page count. A sorted array of u32 Wikipedia IDs follows, one per page appearing at either end of an edge. Array positions are the internal IDs. Both graph blocks use those consecutive IDs. Search translates its endpoints and returned paths at the boundary. An isolated page still resolves by its Wikipedia ID and has a zero-hop path to itself.

The forward block comes first, followed by the reverse block. Each block contains:

1. Two u32s giving the encoded payload length in bytes and number of nonempty lists.
2. Sorted neighbor IDs encoded as unsigned LEB128 differences, starting from zero for each list. Each direction must fit in fewer than 2^32 bytes of encoded links.
3. One entry per 64 internal IDs with a u32 count of preceding nonempty lists and a u64 bitmap. The number of set bits below a page's bit plus the preceding count gives its row.
4. A u32 payload byte offset and u32 link count per nonempty list, then a final u32 offset equal to the payload length. Search compares frontier costs using these counts before reading any links.

## Build a dataset

Install the repository's Python dependencies, Python 3.11 or newer, and `rustc`. From the repository root, select an available [English Wikipedia dump date](https://dumps.wikimedia.org/enwiki/) and run:

```sh
python scripts/download_wikipedia_dump.py YYYYMMDD /path/to/dumps
python scripts/build_wikipedia_graph.py /path/to/dumps /path/to/new-dataset --binary-edges
```

The graph builder’s output directory must not exist. Packing scans the edge file once to mark active IDs before writing either direction. In addition to the link indexes, the packer needs four bytes per possible page ID for a temporary map and four bytes per active page for the reverse map (about 324 MiB and 28 MiB respectively for December 2026). The downloader checks Wikimedia's checksum manifest; the builder uses bounded-memory temporary files and publishes only after validation. Both commands reserve 2 GiB of free space by default. The December 2026 English build used about 32 GiB at its sampled peak including the downloaded inputs; allow at least 45–50 GiB free, plus normal system headroom. Future dumps can be larger. The packed format supports fewer than 2^32 page IDs and edges.

To resume an interrupted download, rerun the same downloader command with the same date, wiki, and directory. It verifies completed dumps and resumes partial downloads, including after a checksum mismatch on a short download. If the downloader asks you to move a file aside, move only the named file to a backup location and rerun the same command. It will recreate a malformed `dump_manifest.json` after checking the completed dumps, or start the named `.part` file from byte zero. If a valid manifest lists a different date or wiki, use the original inputs or a new directory.

For a resumable build, use `--prepare-only --binary-edges` with the same input and output paths; then pass the printed partial directory to `--resume-prepared PATH --binary-edges`. Keep the input dumps unchanged. An ordinary one-command build starts over after interruption and leaves its partial directory for inspection.

The standalone Rust preparation command accepts a directory with `page.sql.gz`, `redirect.sql.gz`, and `linktarget.sql.gz`, and writes `stage.sqlite` plus `redirects.tsv` into a new private work directory:

```sh
python -m sdow.dump_prepare /path/to/dumps /path/to/preparation-work
```

It requires `rustc`, `gzip` on `PATH`, and the SQLite library available to the system linker. The database tables and redirect file match the Python preparation outputs. The dense page-ID lookups default to a maximum page ID of 100,000,000; set `SDOW_DUMP_PREPARE_MAX_PAGE_ID` to raise this bound only when the available memory can support the larger arrays. SQL lines default to a 64 MiB limit; set `SDOW_DUMP_MAX_LINE_BYTES` if a valid dump requires longer lines. Use an empty work directory; on failure, partial files remain for inspection and the command refuses to reuse them. `stage.sqlite` is published only after preparation completes. This opt-in comparison tool is not wired into the normal dataset build workflow; that integration is deferred.

To compare Rust link mapping, external sorting, and graph packing against the Python path, use the prepared database and the same dump's pagelinks file:

```sh
python -m sdow.rust_graph /path/to/preparation-work/stage.sqlite /path/to/dumps/pagelinks.sql.gz /path/to/graph-work /path/to/graph.bin
```

The command writes a deduplicated binary `edges.bin` checkpoint and an SDW3 graph. Temporary sort runs use delta-varint compression and are removed after success or an ordinary reported failure. The page lookup limit defaults to 100,000,000 IDs through `SDOW_DUMP_PREPARE_MAX_PAGE_ID`; the linktarget limit defaults to 150,000,000 through `SDOW_GRAPH_MAX_TARGET_ID`. The December retained linktarget maximum is about 133.7 million. Raise either limit only after checking memory: each lookup slot uses four bytes, in addition to the graph mapping and reverse-transpose scratch space. Reverse scratch defaults to 2^28 32-bit words (1 GiB); set `SDOW_GRAPH_REVERSE_WORDS` lower to trade more scans for less memory. This remains an opt-in comparison path, not part of the normal build workflow.

Only local redirects are resolved. Redirects with a nonempty interwiki prefix, and local redirect chains that end at one, are excluded from title lookup and graph edges; even a prefix that happens to point back to the same wiki is excluded. Rebuild existing graph artifacts to apply this behavior. The builder requires a redirect dump containing the `rd_interwiki` column and rejects older schemas that omit it. Prepared checkpoints from before this change are rejected; start a new preparation.

New builds use the [compact title index and inline redirect targets](data-source.md#current-dataset-schema). The backend also accepts older metadata with a separate redirects table. Datasets without the supplemental Unicode index retain SQLite's ASCII-only case matching.

For a private rehearsal, stop before publication. Check the manifest date, source checksums, graph format and counts. Start the API below with a disposable history database and `SDOW_VERIFY_GRAPH=1`. Test article, redirect and Unicode lookups and compare known paths with a build from the same dump. Record the actual file sizes and free space before planning a cutover.

## Publish a dataset

Publish only a fresh, closed English Wikipedia build. Keep search history, backups and credentials separate. Use one publisher at a time, a signed-in Google Cloud CLI and a billing project authorized for Requester Pays. The datasets bucket uses uniform IAM access.

```sh
python -m pip install -r scripts/requirements-datasets.txt
python scripts/publish_wikipedia_dataset.py /path/to/new-dataset --billing-project YOUR_PROJECT
```

Allow temporary disk space for both gzip files plus 2 GiB. The command validates the graph, metadata schema and manifest, then compresses locally. It copies the previous four files into `archive/YYYYMMDD/` in Coldline and verifies them before removing the old `latest/SHA256SUMS`. If that date already holds a different packed graph format, it archives the previous release under `archive/YYYYMMDD/<format>/` to preserve both immutable releases. It replaces changed files in Standard storage using generation checks and writes `SHA256SUMS` for the uncompressed files and manifest last. Readers can briefly see a mix of versions.

If interrupted, rerun with the identical build and compression environment. Matching uploads are reusable, including a same-date release that changes packed graph format. On a conflict, stop and inspect both prefixes. Never delete partial files to force a retry. A same-date release with the same packed graph format is rejected; check the manifest and download checksums to see whether publication finished. For rollback, point readers to the verified previous archive while investigating. Keep that archive intact.

Verify the [public download](data-source.md#latest) with a separate billed reader. Update the date, file links, sizes and costs under Latest, including the totals. In [All releases](data-source.md#all-releases), change the previous release to its dated Coldline archive URL and cost, then add the new release at the top and increment the release count. Update the website facts below. Publication leaves the running API unchanged.

## Run the API

```sh
rustc --edition=2021 -O sdow/rust/search.rs -o /path/to/sdow-rust-worker
export SDOW_DATA_DIR=/path/to/new-dataset
export SDOW_SEARCHES_DATABASE=/path/to/searches.sqlite
export SDOW_RUST_SEARCH_BINARY=/path/to/sdow-rust-worker
flask --app sdow.server run
```

The history file must already exist with the schema in `sql/createSearchesTable.sql`; use the verified cutover procedure to preserve existing history. Set `SDOW_OFFLINE=1` to use local titles without requesting descriptions and images from Wikipedia.

Rust workers have a deadline and bounded waiting queue, response size, sampled worker memory and restart rate. A failure returns HTTP 503 rather than partial paths; the supervisor starts a replacement when appropriate. Configure limits with `SDOW_RUST_TIMEOUT_SECONDS`, `SDOW_RUST_MAX_WAITING`, `SDOW_RUST_MAX_RESPONSE_BYTES`, `SDOW_RUST_MAX_WORKER_MIB`, `SDOW_RUST_MAX_POOL_MIB` and `SDOW_RUST_MAX_RESTARTS_PER_MINUTE`. `SDOW_RUST_SEARCH_WORKERS` defaults to one. Memory limits are sampled, not hard OS caps, and exclude clean file-backed graph pages. Each web process creates its own pool; do not use Gunicorn `--preload`.

The backend checks graph boundaries and its metadata counts. Set `SDOW_VERIFY_GRAPH=1` to verify its full SHA-256 on startup, at the cost of reading the entire graph. Use only trusted immutable artifacts.

## Update the website

When deploying a new dataset:

1. Update the Wikipedia data date in the About section in `website/src/components/Home.tsx` to match the dump date in the dataset manifest.
2. Regenerate the facts shown on the website:

   ```sh
   python scripts/generate_wikipedia_facts.py /path/to/new-dataset --output website/src/resources/wikipediaFacts.json
   ```

   The command verifies that the graph checksum matches the metadata, then reads article titles and link counts from the new dataset.
3. Review the resulting JSON before publishing the website. Coordinate the website update with the server cutover so the displayed date matches the deployed graph.
