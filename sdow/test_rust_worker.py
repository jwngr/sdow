"""Compare the Rust worker with an independent all-pairs graph oracle."""
import shutil
import struct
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
                            str(ROOT / 'sdow/rust/search.rs'), '-o', worker],
                           check=True, timeout=120)
            subprocess.run([sys.executable, str(ROOT / 'sdow/rust_search_oracle.py'), worker],
                           check=True, timeout=120)

    @unittest.skipUnless(shutil.which('rustc'), 'rustc is required')
    def test_corrupt_offsets_fail_before_degree_arithmetic(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = str(Path(directory) / 'rust-worker')
            subprocess.run(['rustc', '--edition=2021', '-O',
                            str(ROOT / 'sdow/rust/search.rs'), '-o', worker],
                           check=True, timeout=120)
            graph = Path(directory) / 'graph.bin'
            valid = [0, 0, 1, 1]
            for forward, reverse, query in [
                ([0, 1, 0, 1], valid, '1 2'),
                (valid, [0, 1, 0, 1], '2 1'),
                ([0, 0, 2, 1], valid, '1 2'),
            ]:
                with self.subTest(forward=forward, reverse=reverse):
                    graph.write_bytes(struct.pack('<II', 3, 1) +
                                      struct.pack('<4Q', *forward) + struct.pack('<I', 2) +
                                      struct.pack('<4Q', *reverse) + struct.pack('<I', 1))
                    result = subprocess.run([worker, str(graph)], input=query + '\n',
                                            text=True, capture_output=True, timeout=10)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('invalid graph offsets', result.stderr)
                    self.assertEqual(result.stdout.strip(), 'READY')


if __name__ == '__main__':
    unittest.main()
