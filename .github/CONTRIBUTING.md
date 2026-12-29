# Contributing

The application has a Rust search worker, a Python Flask API, and a React/TypeScript website. To build a dataset and run the API locally, follow [the packed graph guide](../docs/building-wikipedia-graph.md). A smaller `simplewiki` dump can be selected with `--wiki simplewiki` when downloading.

To run the website, install Node.js using the version in `website/.nvmrc`, then run `npm ci` and `npm start` in `website/`. The development site runs at `http://localhost:3000`.

Run the backend tests from the repository root with Python 3.11 or newer, Rust and the dependencies in `requirements.txt` and `scripts/requirements-datasets.txt`:

```sh
python -m unittest discover -s sdow -p 'test_*.py' -v
python -m unittest discover -s scripts -p 'test_*.py' -v
python -m unittest discover -s infra/gcp -p 'test_*.py' -v
```

The root `.terraform-version` file pins Terraform for local version managers. Keep it in sync with the version in `backend-ci.yml`.

Changes to `trusted-staging-preview.yml` do not take effect until the caller is repinned to a reviewed commit and the staging workload identity trust policy is updated to trust that same revision. Coordinate those changes separately.
