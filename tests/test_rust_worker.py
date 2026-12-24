"""Compare the Rust worker with an independent all-pairs graph oracle."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class RustWorkerTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('rustc'), 'rustc is required')
    def test_all_shortest_paths_on_directed_graphs(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = str(Path(directory) / 'rust-worker')
            subprocess.run(['rustc', '--edition=2021', '-O',
                            str(ROOT / 'sdow/native/rust_search.rs'), '-o', worker],
                           check=True, timeout=120)
            subprocess.run([sys.executable, str(ROOT / 'benchmarks/backend_native/test_workers.py'), worker],
                           check=True, timeout=120)


if __name__ == '__main__':
    unittest.main()
