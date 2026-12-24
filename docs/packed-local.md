# Build and search a packed Wikipedia graph

The packed backend keeps the graph in memory-mapped files and can use a supervised Rust worker to find all shortest paths. The legacy SQLite/Python backend remains the default. Each dataset consists of an immutable `graph.bin` and matching `metadata.sqlite`; publish a new directory rather than editing a live graph. Search history remains in a separate SQLite database.

## Build a dataset

Install the repository's Python dependencies, Python 3.11 or newer, and `rustc`. From the repository root, select an available [English Wikipedia dump date](https://dumps.wikimedia.org/enwiki/) and run:

```sh
python scripts/download_wikipedia_dump.py YYYYMMDD /path/to/dumps
python scripts/guard_packed_build.py /path/to/dumps /path/to/new-dataset --binary-edges
```

The output directory must not exist. The downloader checks Wikimedia's checksum manifest; the builder uses bounded-memory temporary files and publishes only after validation. Both commands reserve 2 GiB of free space by default. The December 2026 English build used about 32 GiB at its sampled peak including the downloaded inputs; allow at least 45–50 GiB free, plus normal system headroom. Future dumps can be larger. The packed format supports fewer than 2^32 page IDs and edges.

For a resumable build, use `--prepare-only --binary-edges` with the same input and output paths; then pass the printed partial directory to `--resume-prepared PATH --binary-edges`. Keep the input dumps unchanged. An ordinary one-command build starts over after interruption and leaves its partial directory for inspection.

Only local redirects are resolved. Redirects with a nonempty interwiki prefix, and local redirect chains that end at one, are excluded from title lookup and graph edges; even a prefix that happens to point back to the same wiki is excluded. The old shell pipeline discarded the prefix and could incorrectly map such redirects to a same-titled local page. The December 2026 English redirect dump had no nonempty interwiki prefixes, but other dumps can differ. Rebuild existing graph artifacts to apply this behavior. The builder requires a redirect dump containing the `rd_interwiki` column and rejects older schemas that omit it. Prepared checkpoints from before this change are rejected; start a new preparation.

## Run the API

```sh
rustc --edition=2021 -O sdow/native/rust_search.rs -o /path/to/sdow-rust-worker
export SDOW_DATA_DIR=/path/to/new-dataset
export SDOW_SEARCHES_DATABASE=/path/to/searches.sqlite
export SDOW_SEARCH_ENGINE=rust
export SDOW_NATIVE_SEARCH_BINARY=/path/to/sdow-rust-worker
flask --app sdow.server run
```

The history file must already exist with the schema in `sql/createSearchesTable.sql`; use the verified cutover procedure to preserve existing history. Set `SDOW_OFFLINE=1` to use local titles without requesting descriptions and images from Wikipedia. To use Python search, unset the native settings or set `SDOW_SEARCH_ENGINE=python`.

Native workers have a deadline and bounded waiting queue, response size, sampled worker memory and restart rate. A failure returns HTTP 503 rather than partial paths; the supervisor starts a replacement when appropriate. Configure limits with `SDOW_NATIVE_TIMEOUT_SECONDS`, `SDOW_NATIVE_MAX_WAITING`, `SDOW_NATIVE_MAX_RESPONSE_BYTES`, `SDOW_NATIVE_MAX_WORKER_MIB`, `SDOW_NATIVE_MAX_POOL_MIB` and `SDOW_NATIVE_MAX_RESTARTS_PER_MINUTE`. `SDOW_NATIVE_SEARCH_WORKERS` defaults to one. Memory limits are sampled, not hard OS caps, and exclude clean file-backed graph pages. Each web process creates its own pool; do not use Gunicorn `--preload`.

The backend checks graph boundaries and its metadata counts. Set `SDOW_VERIFY_GRAPH=1` to verify its full SHA-256 on startup, at the cost of reading the entire graph. Use only trusted immutable artifacts.
