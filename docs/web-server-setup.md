# Web server setup

The production deployment uses Terraform, a Rust graph-search worker, and a Python Flask API. See the [GCP deployment guide](../infra/gcp/README.md) to prepare a candidate VM and the [cutover procedure](simple-cutover.md) to transfer search history and move traffic.
