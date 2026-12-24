# Contributing

The application has a Rust search worker, a Python Flask API, and a React/TypeScript website. To build a dataset and run the API locally, follow [the packed graph guide](../docs/packed-local.md). A smaller `simplewiki` dump can be selected with `--wiki simplewiki` when downloading.

To run the website, install Node.js using the version in `website/.nvmrc`, then run `npm ci` and `npm start` in `website/`. The development site runs at `http://localhost:3000`.

Run the backend tests from the repository root with Python 3.11 or newer, Rust and the dependencies in `requirements.txt`:

```sh
python -m unittest discover -s tests -p 'test_*.py' -v
python -m unittest discover -s benchmarks/dump_pipeline -p 'test_build.py' -v
python scripts/test_download_wikipedia_dump.py
```
