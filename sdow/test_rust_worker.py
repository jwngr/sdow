"""Compare the Rust worker with an independent all-pairs graph oracle."""
import itertools
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sdow.pack_graph import write_dense_header, write_direction
from sdow.rust_search import RustSearch, RustSearchError

if __package__:
    from ._test_support import search_worker
else:
    from _test_support import search_worker

ROOT = Path(__file__).resolve().parents[1]


class RustWorkerTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('rustc'), 'rustc is required')
    def test_sparse_index_across_frontier_batches(self):
        # Only odd vertices in the second frontier have outgoing links.
        # Extra incoming links force both expansions to go forward.
        edges = [(0, i) for i in range(1, 131)]
        edges.extend((i, 263) for i in range(1, 263) if i % 2 or i > 130)
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory) / 'sparse.bin'
            with graph.open('wb') as stream:
                # All IDs are active, so the dense mapping is the identity.
                write_dense_header(stream, 264, len(edges), edges)
                write_direction(stream, 264, len(edges), edges)
                write_direction(stream, 264, len(edges), sorted((b, a) for a, b in edges))
            result = subprocess.run([search_worker(), graph], input='0 263\n', check=True,
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(json.loads(result.stdout.splitlines()[1]),
                             [[0, i, 263] for i in range(129, 0, -2)])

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

    def test_oracle_requires_worker_executable(self):
        result = subprocess.run([sys.executable, str(ROOT / 'sdow/rust_search_oracle.py')],
                                capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('WORKER', result.stderr)

    @unittest.skipUnless(shutil.which('rustc'), 'rustc is required')
    def test_all_shortest_paths_on_directed_graphs(self):
        subprocess.run([sys.executable, '-m', 'sdow.rust_search_oracle', str(search_worker())],
                       cwd=ROOT, check=True, timeout=120)

    @unittest.skipUnless(shutil.which('rustc'), 'rustc is required')
    def test_oversized_paths_are_rejected_without_restarting_worker(self):
        # Every pair of adjacent layers is fully connected. A small graph
        # has 2**18 shortest paths to the far end, and only two to node 3.
        layers = [[0]] + [[i, i + 1] for i in range(1, 37, 2)] + [[37]]
        edges = [(a, b) for left, right in zip(layers, layers[1:]) for a in left for b in right]
        nodes = 38
        packed = bytearray(struct.pack('<II', nodes, len(edges)))
        for direction in (edges, [(b, a) for a, b in edges]):
            offsets, neighbors = [0], []
            for node in range(nodes):
                neighbors.extend(sorted(b for a, b in direction if a == node))
                offsets.append(len(neighbors))
            packed.extend(struct.pack(f'<{nodes + 1}Q{len(edges)}I', *offsets, *neighbors))
        with tempfile.TemporaryDirectory() as directory:
            graph = Path(directory) / 'layers.bin'
            graph.write_bytes(packed)
            pool = RustSearch(search_worker(), graph, nodes, timeout=3, max_response_bytes=64)
            self.addCleanup(pool.close)
            worker = next(iter(pool.processes))
            for _ in range(2):
                with self.assertRaisesRegex(RustSearchError, 'response limit exceeded'):
                    pool.search(0, 37)
            self.assertEqual(sorted(pool.search(0, 3)), [[0, 1, 3], [0, 2, 3]])
            self.assertEqual(pool.search(37, 0), [])
            self.assertEqual(pool.processes, {worker})
            self.assertIsNone(worker.poll())

            expected = [[0, *middle, 7] for middle in itertools.product(*layers[1:4])]
            size = len(json.dumps(expected)) + 1  # Include the protocol newline.
            exact = RustSearch(search_worker(), graph, nodes, max_response_bytes=size)
            self.addCleanup(exact.close)
            self.assertEqual(sorted(exact.search(0, 7)), expected)
            over = RustSearch(search_worker(), graph, nodes, max_response_bytes=size - 1)
            self.addCleanup(over.close)
            with self.assertRaisesRegex(RustSearchError, 'response limit exceeded'):
                over.search(0, 7)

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
