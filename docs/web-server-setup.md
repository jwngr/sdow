# Web server setup

The production deployment uses Terraform, a Rust graph-search worker, and a Python Flask API. Follow the [graph build guide](building-wikipedia-graph.md) to build a dataset, the [GCP deployment guide](../infra/gcp/README.md) to prepare a candidate VM, and [deploying a replacement server](deploying-a-new-server.md) to transfer search history and move traffic.
