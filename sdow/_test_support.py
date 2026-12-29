"""Shared test helpers for the Rust search worker."""
import atexit
from functools import cache
import os
from pathlib import Path
import subprocess
import tempfile


@cache
def search_worker():
    """Use the packaged release worker in CI or build one locally."""
    if executable := os.environ.get('SDOW_TEST_RUST_SEARCH_BINARY'):
        return Path(executable)
    directory = tempfile.TemporaryDirectory()
    worker = Path(directory.name) / 'rust-worker'
    source = Path(__file__).resolve().parent / 'rust' / 'search.rs'
    try:
        subprocess.run(['rustc', '--edition=2021', '-O', str(source), '-o', str(worker)],
                       check=True, timeout=120)
    except BaseException:
        directory.cleanup()
        raise
    atexit.register(directory.cleanup)
    return worker
