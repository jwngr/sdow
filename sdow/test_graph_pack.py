import gzip
import os
import random
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from sdow.pack_graph import pack_binary

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('rustc'), 'rustc is required')
class GraphPackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.directory.name) / 'graph-pack'
        subprocess.run([
            'rustc', '--edition=2021', '-O', str(ROOT / 'sdow/rust/graph_pack.rs'),
            '-lsqlite3', '-o', str(cls.binary),
        ], check=True, timeout=120, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def command(self, *args, env=None, **kwargs):
        return subprocess.run([str(self.binary), *map(str, args)], env=env, **kwargs)

    def reference_pack(self, edges, nodes):
        reference = self.work / 'reference'
        reference.mkdir()
        with sqlite3.connect(reference / 'stage.sqlite') as db:
            db.execute('CREATE TABLE pages(id INTEGER PRIMARY KEY)')
            db.executemany('INSERT INTO pages VALUES (?)', ((i,) for i in range(nodes)))
        (reference / 'edges.bin').write_bytes(b''.join(struct.pack('<Q', key) for key in edges))
        pack_binary(reference)
        return (reference / 'graph.bin').read_bytes()

    def test_compressed_multirun_sort_and_truncated_input(self):
        pairs = [(0, 0), (0, 4), (1, 2), (2, 8), (4, 1), (1, 2)] * 3
        random.Random(9).shuffle(pairs)
        keys = [(a << 32) | b for a, b in pairs]
        raw = b''.join(struct.pack('<Q', key) for key in keys)
        result = self.command('sort', self.work / 'runs', input=raw, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, check=True,
                              env=dict(os.environ, SDOW_GRAPH_SORT_CHUNK_KEYS='2'))
        expected = b''.join(struct.pack('<Q', key) for key in sorted(set(keys)))
        self.assertEqual(result.stdout, expected)

        failed = self.command('sort', self.work / 'truncated', input=b'abc',
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(b'partial edge key', failed.stderr)
        self.assertFalse((self.work / 'truncated').exists())

    def test_dense_graph_matches_python_with_zero_id_and_oversized_reverse_row(self):
        pairs = [(0, 0), (0, 7), (1, 7), (2, 7), (3, 7), (4, 7), (5, 7), (7, 1)]
        edges = sorted(set((a << 32) | b for a, b in pairs))
        edge_file = self.work / 'edges.bin'
        edge_file.write_bytes(b''.join(struct.pack('<Q', key) for key in edges))
        output = self.work / 'rust.bin'
        result = self.command('pack', 8, edge_file, output,
                              env=dict(os.environ, SDOW_GRAPH_REVERSE_WORDS='2'),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(output.read_bytes(), self.reference_pack(edges, 8))

    def test_empty_edge_graph_matches_python(self):
        edge_file = self.work / 'empty.bin'
        edge_file.write_bytes(b'')
        output = self.work / 'empty-graph.bin'
        result = self.command('pack', 5, edge_file, output,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(output.read_bytes(), self.reference_pack([], 5))

    def test_build_maps_pagelinks_and_does_not_publish_on_bad_input(self):
        stage = self.work / 'stage.sqlite'
        with sqlite3.connect(stage) as db:
            db.executescript('''
              CREATE TABLE pages(id INTEGER PRIMARY KEY, title BLOB, is_redirect INTEGER);
              CREATE TABLE target(id INTEGER PRIMARY KEY, page INTEGER);
              CREATE TABLE redirects(src INTEGER PRIMARY KEY, dst INTEGER);
              CREATE TABLE excluded_redirects(id INTEGER PRIMARY KEY);
            ''')
            db.executemany('INSERT INTO pages VALUES (?, ?, ?)', [
                (1, b'A', 0), (2, b'B', 0), (3, b'R', 1),
                (4, b'External', 1), (5, b'ViaExternal', 1),
                (6, b'C1', 1), (7, b'C2', 1),
            ])
            db.executemany('INSERT INTO redirects VALUES (?, ?)', [(3, 2), (6, 7), (7, 6)])
            db.executemany('INSERT INTO excluded_redirects VALUES (?)', [(4,), (5,)])
            db.executemany('INSERT INTO target VALUES (?, ?)', [
                (10, 1), (11, 2), (12, 3), (13, 4), (14, 5), (15, 6),
            ])
        dumps = self.work / 'dumps'
        dumps.mkdir()
        pagelinks = dumps / 'pagelinks.sql.gz'
        with gzip.open(pagelinks, 'wb') as out:
            out.write(b'''CREATE TABLE `pagelinks` (
              `pl_from` int,
              `pl_from_namespace` int,
              `pl_target_id` int
            ) ENGINE=x;
            INSERT INTO `pagelinks` VALUES
              (1,0,11),(3,0,10),(1,0,12),(4,0,10),(5,0,10),(1,0,13),(1,1,10),(999,0,10),(1,0,4294967296);
            ''')
        work = self.work / 'build'
        graph = self.work / 'graph.bin'
        result = self.command('build', stage, pagelinks, work, graph,
                              env=dict(os.environ, SDOW_GRAPH_SORT_CHUNK_KEYS='2', SDOW_GRAPH_REVERSE_WORDS='1'),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        expected = b''.join(struct.pack('<Q', (a << 32) | b) for a, b in [(1, 2), (2, 1)])
        self.assertEqual((work / 'edges.bin').read_bytes(), expected)

        bad_dump = dumps / 'bad.sql.gz'
        with gzip.open(bad_dump, 'wb') as out:
            out.write(b'''CREATE TABLE `pagelinks` (
              `pl_from` int,
              `pl_from_namespace` int,
              `pl_target_id` int
            ) ENGINE=x;
            INSERT INTO `pagelinks` VALUES (1,0,11),(broken);
            ''')
        failed_graph = self.work / 'failed.bin'
        failed = self.command('build', stage, bad_dump, self.work / 'failed-work', failed_graph,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(failed.returncode, 0)
        self.assertFalse(failed_graph.exists())
        self.assertFalse(list((self.work / 'failed-work').glob('.graph-sort-runs-*')))

        for index, row in enumerate((b"(1,'oops',11)", b'(anything,1,garbage)', b"(1,'0',11)")):
            with gzip.open(bad_dump, 'wb') as out:
                out.write(b'CREATE TABLE `pagelinks` (\n `pl_from` int,\n `pl_from_namespace` int,\n `pl_target_id` int\n);\nINSERT INTO `pagelinks` VALUES ' + row + b';\n')
            failed = self.command('build', stage, bad_dump, self.work / f'bad-{index}', self.work / f'bad-{index}.bin',
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn(b'malformed pagelinks numeric tuple', failed.stderr)

        with gzip.open(bad_dump, 'wb') as out:
            out.write(b'error\n')
        failed = self.command('build', stage, bad_dump, self.work / 'empty-work', self.work / 'empty.bin',
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(b'missing pagelinks schema', failed.stderr)

        with sqlite3.connect(stage) as db:
            db.execute('INSERT INTO target VALUES (?, ?)', (100_000_001, 1))
        capped_graph = self.work / 'capped.bin'
        capped = self.command('build', stage, pagelinks, self.work / 'capped-work', capped_graph,
                              env=dict(os.environ, SDOW_GRAPH_MAX_TARGET_ID='100000000'),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(capped.returncode, 0)
        self.assertIn(b'linktarget ID 100000001 exceeds SDOW_GRAPH_MAX_TARGET_ID (100000000)', capped.stderr)
        self.assertFalse(capped_graph.exists())
        self.assertFalse(list((self.work / 'capped-work').glob('.graph-sort-runs-*')))

    def test_build_multimerge_with_partial_final_chunk(self):
        stage = self.work / 'merge-stage.sqlite'
        with sqlite3.connect(stage) as db:
            db.executescript('''
              CREATE TABLE pages(id INTEGER PRIMARY KEY, title BLOB, is_redirect INTEGER);
              CREATE TABLE target(id INTEGER PRIMARY KEY, page INTEGER);
              CREATE TABLE redirects(src INTEGER PRIMARY KEY, dst INTEGER);
              CREATE TABLE excluded_redirects(id INTEGER PRIMARY KEY);
            ''')
            db.executemany('INSERT INTO pages VALUES (?, ?, 0)', ((i, str(i).encode()) for i in range(1, 131)))
            db.executemany('INSERT INTO target VALUES (?, ?)', ((1000 + i, i) for i in range(1, 131)))
        dumps = self.work / 'merge-dumps'
        dumps.mkdir()
        pagelinks = dumps / 'pagelinks.sql.gz'
        rows = ','.join(f'({source},0,{1000 + source + 1})' for source in range(1, 130))
        with gzip.open(pagelinks, 'wb') as out:
            out.write(('CREATE TABLE `pagelinks` (\n `pl_from` int,\n `pl_from_namespace` int,\n `pl_target_id` int\n) ENGINE=x;\n'
                       f'INSERT INTO `pagelinks` VALUES {rows};\n').encode())
        work = self.work / 'merge-work'
        graph = self.work / 'merge-graph.bin'
        result = self.command('build', stage, pagelinks, work, graph,
                              env=dict(os.environ, SDOW_GRAPH_SORT_CHUNK_KEYS='2'),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        keys = [(source << 32) | (source + 1) for source in range(1, 130)]
        self.assertEqual((work / 'edges.bin').read_bytes(), b''.join(struct.pack('<Q', key) for key in keys))
        self.assertEqual(graph.read_bytes(), self.reference_pack(keys, 131))

    def test_pack_refuses_existing_output_without_changing_it(self):
        edges = self.work / 'edges.bin'
        edges.write_bytes(struct.pack('<Q', (1 << 32) | 2))
        output = self.work / 'graph.bin'
        output.write_bytes(b'keep')
        result = self.command('pack', 3, edges, output, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(output.read_bytes(), b'keep')

    def test_missing_stage_is_not_created_and_pack_range_is_bounded(self):
        missing = self.work / 'missing.sqlite'
        result = self.command('build', missing, self.work / 'no-dump.gz', self.work / 'work', self.work / 'graph.bin',
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(missing.exists())
        edges = self.work / 'empty-edges.bin'; edges.write_bytes(b'')
        result = self.command('pack', 5, edges, self.work / 'capped-graph.bin',
                              env=dict(os.environ, SDOW_DUMP_PREPARE_MAX_PAGE_ID='3'),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'exceeds SDOW_DUMP_PREPARE_MAX_PAGE_ID (3)', result.stderr)
        self.assertFalse((self.work / 'capped-graph.bin').exists())


if __name__ == '__main__':
    unittest.main()
