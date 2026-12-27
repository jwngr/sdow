"""Compare the Rust worker with an independent all-pairs graph oracle."""
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if __package__:
    from ._test_support import search_worker
else:
    from _test_support import search_worker

ROOT = Path(__file__).resolve().parents[1]


class RustWorkerTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('rustc'), 'rustc is required')
    def test_collects_late_parents_across_read_batches(self):
        # One extra incoming link at the target makes the worker expand
        # forward twice. All 65 vertices in the second layer reach it.
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory) / 'fan.bin'
            with graph.open('wb') as stream:
                stream.write(struct.pack('<II', 68, 131))
                stream.write(struct.pack('<69Q', 0, *range(65, 132), 131))
                stream.write(struct.pack('<131I', *range(1, 66), *([67] * 66)))
                stream.write(struct.pack('<69Q', 0, *range(66), 65, 131))
                stream.write(struct.pack('<131I', *([0] * 65), *range(1, 67)))
            result = subprocess.run([search_worker(), graph], input='0 67\n', check=True,
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(json.loads(result.stdout.splitlines()[1]),
                             [[0, i, 67] for i in range(65, 0, -1)])

    @unittest.skipUnless(shutil.which('rustc'), 'rustc is required')
    def test_equal_frontier_cost_keeps_backward_tie_break_and_path_order(self):
        # 0 -> {1, 2} -> 3. Both steps tie on edge count, even though the
        # second compares frontiers containing one and two vertices.
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory) / 'diamond.bin'
            graph.write_bytes(struct.pack('<II', 4, 4)
                              + struct.pack('<5Q4I', 0, 2, 3, 4, 4, 1, 2, 3, 3)
                              + struct.pack('<5Q4I', 0, 0, 1, 2, 4, 0, 0, 1, 2))
            result = subprocess.run([search_worker(), graph], input='0 3\n', check=True,
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(result.stdout.splitlines(), ['READY', '[[0, 2, 3], [0, 1, 3]]'])

    @unittest.skipUnless(shutil.which('rustc'), 'rustc is required')
    def test_crossed_paths_distinguish_forward_and_backward_ties(self):
        # Every step ties. Unlike the diamond, crossing the middle edges
        # makes always expanding forward return the two paths in reverse order.
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory) / 'crossed.bin'
            graph.write_bytes(struct.pack('<II', 6, 6)
                              + struct.pack('<7Q6I', 0, 2, 3, 4, 5, 6, 6, 1, 2, 4, 3, 5, 5)
                              + struct.pack('<7Q6I', 0, 0, 1, 2, 3, 4, 6, 0, 0, 2, 1, 3, 4))
            result = subprocess.run([search_worker(), graph], input='0 5\n', check=True,
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(json.loads(result.stdout.splitlines()[1]),
                             [[0, 1, 4, 5], [0, 2, 3, 5]])

    @unittest.skipUnless(shutil.which('rustc'), 'rustc is required')
    def test_all_shortest_paths_on_directed_graphs(self):
        subprocess.run([sys.executable, str(ROOT / 'sdow/rust_search_oracle.py'), str(search_worker())],
                       check=True, timeout=120)

    @unittest.skipUnless(shutil.which('rustc'), 'rustc is required')
    def test_corrupt_offsets_fail_before_degree_arithmetic(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = search_worker()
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
