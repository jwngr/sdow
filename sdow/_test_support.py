"""Shared test helpers for the Rust search worker."""
import atexit
from functools import cache
from pathlib import Path
import subprocess
import tempfile


@cache
def search_worker():
    """Build once per test process and retain the temporary binary until exit."""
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
