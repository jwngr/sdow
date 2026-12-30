from contextlib import closing
import gzip
import hashlib
import json
import os
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from ._test_support import search_worker
else:
    from _test_support import search_worker

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BUILD_SCRIPT = ROOT / 'scripts' / 'build_wikipedia_graph.py'

SCHEMAS = {
    'page': ('page_id', 'page_namespace', 'page_title', 'page_is_redirect'),
    'redirect': ('rd_from', 'rd_namespace', 'rd_title', 'rd_interwiki', 'rd_fragment'),
    'linktarget': ('lt_id', 'lt_namespace', 'lt_title'),
    'pagelinks': ('pl_from', 'pl_from_namespace', 'pl_target_id'),
}


def write_dump(directory: Path, records: dict[str, str], schemas=None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    active_schemas = schemas or SCHEMAS
    for name, data in records.items():
        with gzip.open(directory / f'{name}.sql.gz', 'wt', encoding='utf-8') as f:
            f.write(f'CREATE TABLE `{name}` (\n')
            for column in active_schemas[name]:
                f.write(f'  `{column}` integer,\n')
            indent = '  ' if name == 'pagelinks' else ''
            f.write(f'{indent}) ENGINE=InnoDB;\n')
            if data:
                f.write(f'INSERT INTO `{name}` VALUES\n{data};\n')
    return directory


def write_dump_manifest(source: Path, wiki: str = 'testwiki', date: str = '20261201') -> dict[str, str]:
    checksums = {}
    for name in ('page', 'redirect', 'linktarget', 'pagelinks'):
        with (source / f'{name}.sql.gz').open('rb') as f:
            checksums[name] = hashlib.file_digest(f, 'sha1').hexdigest()
    (source / 'dump_manifest.json').write_text(json.dumps({
        'format': 'sdow-dump-v1',
        'wiki': wiki,
        'date': date,
        'sha1': checksums,
    }))
    return checksums


def run_build(source: Path, output: Path, *extra_args: str, check: bool = True):
    return subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), str(source), str(output), *extra_args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=check,
    )


class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker = search_worker()
        cls.env_patch = mock.patch.dict(os.environ, {'SDOW_RUST_SEARCH_BINARY': str(cls.worker)})
        cls.env_patch.start()

    @classmethod
    def tearDownClass(cls):
        cls.env_patch.stop()

    def open_database(self, artifact: Path):
        from sdow.database import Database
        database = Database(
            str(artifact / 'metadata.sqlite'),
            str(artifact / 'searches.sqlite'),
            str(artifact / 'graph.bin'),
        )
        self.addCleanup(database.searches_conn.close)
        self.addCleanup(database.sdow_conn.close)
        self.addCleanup(database.rust_search.close)
        return database

    def test_sparse_groups_and_multibyte_deltas(self):
        from sdow.pack_graph import MAGIC, write_direction
        from sdow.packed_graph import PackedGraph

        edges = [(0, 0), (0, 63), (0, 64), (63, 16448), (64, 16448), (16448, 0)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'graph.bin'
            with path.open('wb') as out:
                out.write(struct.pack('<8sII', MAGIC, 17000, len(edges)))
                write_direction(out, 17000, len(edges), edges)
                write_direction(out, 17000, len(edges), sorted((b, a) for a, b in edges))
            with closing(PackedGraph(path)) as graph:
                ids = [0, 63, 64, 128, 16448, 16999]
                self.assertEqual(graph.fetch_outgoing_links_count(ids), len(edges))
                self.assertEqual([(a, b) for a, row in graph.fetch_outgoing_links(ids) for b in row], edges)
                self.assertEqual(sorted((a, b) for b, row in graph.fetch_incoming_links(ids) for a in row), edges)
            result = subprocess.run(
                [self.worker, path],
                input='0 16448\n128 64\n',
                text=True,
                capture_output=True,
                check=True,
                timeout=10,
            )
            self.assertEqual(result.stdout.splitlines(), ['READY', '[[0, 64, 16448], [0, 63, 16448]]', '[]'])

    def test_dense_ids_preserve_gaps_and_path_order(self):
        from sdow.pack_graph import write_dense_header, write_direction
        from sdow.packed_graph import PackedGraph

        edges = [(0, 63), (0, 30000), (63, 70000), (30000, 70000)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'graph.bin'
            with path.open('wb') as out:
                mapping, active = write_dense_header(out, 80000, 4, edges)
                for pairs in (edges, sorted((b, a) for a, b in edges)):
                    write_direction(out, active, 4, ((mapping[a], mapping[b]) for a, b in pairs))
            with closing(PackedGraph(path)) as graph:
                self.assertEqual((graph.nodes, graph.active), (80000, 4))
                self.assertEqual(graph.fetch_outgoing_links_count([0, 1, 70000, 79999]), 2)
                self.assertEqual(
                    [(v, list(row)) for v, row in graph.fetch_incoming_links([70000])],
                    [(70000, [63, 30000])],
                )
            result = subprocess.run(
                [self.worker, path],
                input='0 70000\n1 70000\n79999 79999\n',
                text=True,
                check=True,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(
                result.stdout.splitlines(),
                ['READY', '[[0, 30000, 70000], [0, 63, 70000]]', '[]', '[[79999]]'],
            )
            good = path.read_bytes()
            for invalid in (good[:19], good[:16] + struct.pack('<I', 80001) + good[20:]):
                path.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    PackedGraph(path)
                self.assertNotEqual(subprocess.run([self.worker, path], input=b'', capture_output=True).returncode, 0)
            for ids in [(0, 0, 30000, 70000), (75, 63, 30000, 70000), (0, 63, 30000, 80000)]:
                path.write_bytes(good[:20] + struct.pack('<4I', *ids) + good[36:])
                with self.assertRaisesRegex(ValueError, 'Invalid dense page IDs'):
                    PackedGraph(path)
                result = subprocess.run([self.worker, path], input=b'', capture_output=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(b'READY', result.stdout)

    def test_rejects_invalid_sparse_graphs(self):
        from sdow.packed_graph import MAGIC, PackedGraph

        header = struct.pack('<8sII', MAGIC, 2, 1)
        block = struct.pack('<IIBIQIII', 1, 1, 1, 0, 1, 0, 1, 1)
        reverse = struct.pack('<IIBIQIII', 1, 1, 0, 0, 2, 0, 1, 1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'graph.bin'
            for content in (header, header + block + reverse[:-1], header + block + reverse + b'x'):
                path.write_bytes(content)
                with self.assertRaises(ValueError):
                    PackedGraph(path)
                self.assertNotEqual(subprocess.run([self.worker, path], input=b'', capture_output=True).returncode, 0)
            for offset, value in [(13, 0), (13, 4), (8, 128), (8, 2), (9, 1), (25, 2)]:
                corrupt = bytearray(block)
                corrupt[offset] = value
                path.write_bytes(header + corrupt + reverse)
                with closing(PackedGraph(path)) as graph, self.assertRaises(ValueError):
                    for _, ids in graph.fetch_outgoing_links([0]):
                        list(ids)
                corrupt = bytearray(reverse)
                corrupt[offset] = value
                path.write_bytes(header + block + corrupt)
                result = subprocess.run([self.worker, path], input=b'0 1\n', capture_output=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)

    def test_packed_graph_reads_both_offset_widths(self):
        from sdow.packed_graph import PackedGraph

        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'graph.bin'
            for width in ('I', 'Q'):
                with self.subTest(width=width):
                    file.write_bytes(
                        struct.pack('<II', 3, 2)
                        + struct.pack(f'<4{width}2I', 0, 1, 2, 2, 1, 2)
                        + struct.pack(f'<4{width}2I', 0, 0, 1, 2, 0, 1)
                    )
                    with closing(PackedGraph(file)) as graph:
                        self.assertEqual(graph.fetch_outgoing_links_count([0, 1]), 2)
                        self.assertEqual(
                            [(node, list(ids)) for node, ids in graph.fetch_incoming_links([1, 2])],
                            [(1, [0]), (2, [1])],
                        )

    def test_packed_graph_rejects_truncation_and_bad_offsets(self):
        from sdow.packed_graph import PackedGraph

        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'graph.bin'
            file.write_bytes(b'123')
            with self.assertRaises(ValueError):
                PackedGraph(file)
            file.write_bytes(struct.pack('<II', 1, 0) + struct.pack('<QQ', 1, 0) + struct.pack('<QQ', 0, 0))
            with self.assertRaises(ValueError):
                PackedGraph(file)
            file.write_bytes(struct.pack('<II', 1, 1) + struct.pack('<QQI', 0, 1, 1) + struct.pack('<QQI', 0, 1, 0))
            with closing(PackedGraph(file)) as graph:
                with self.assertRaisesRegex(ValueError, 'invalid page ID'):
                    for _, ids in graph.fetch_outgoing_links([0]):
                        list(ids)

    def test_chains_cycles_escaped_titles_and_edges(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = write_dump(root / 'input', {
                'page': (
                    "(1,0,'A',0),(2,0,'B',0),(3,0,'C',1),(4,0,'D',1),"
                    "(5,0,'O\\'Brien',0),(6,0,'E',1),(7,0,'F',1),"
                    "(8,1,'Other',0),(9,0,'Backslash\\\\Name',0),"
                    "(10,0,'Line\\nBreak',0),(11,0,'École',0)"
                ),
                'redirect': (
                    "(3,0,'D',NULL,NULL),(4,0,'B',NULL,NULL),"
                    "(6,0,'F',NULL,NULL),(7,0,'E',NULL,NULL)"
                ),
                'linktarget': (
                    "(11,0,'A'),(12,0,'B'),(13,0,'C'),(15,0,'O\\'Brien'),"
                    "(16,1,'Other'),(17,0,'Missing'),(18,0,'Backslash\\\\Name'),"
                    "(19,0,'Line\\nBreak'),(20,0,'École')"
                ),
                'pagelinks': (
                    '(1,0,13),(1,0,12),(1,0,11),(3,0,15),(5,0,15),'
                    '(8,1,11),(1,0,17),(1,0,16),(1,0,18),(1,0,19),(1,0,20)'
                ),
            })
            write_dump_manifest(source, wiki='testwiki', date='20261201')
            artifact = root / 'artifact'
            run_build(source, artifact)

            # Temporary build files must be cleaned up.
            for temp_name in ('edges.bin', 'pages_meta.bin', 'redirects.tsv', '.dump-builder', '.pack-graph'):
                self.assertFalse((artifact / temp_name).exists(), f'{temp_name} was not cleaned up')

            self.assertTrue((artifact / 'searches.sqlite').is_file())
            self.assertTrue((artifact / 'build_stats.json').is_file())

            manifest = json.loads((artifact / 'manifest.json').read_text())
            self.assertEqual(manifest['format'], 'sdow-packed-v3')
            self.assertEqual(manifest['source']['format'], 'sdow-dump-v1')
            self.assertEqual(manifest['source']['wiki'], 'testwiki')
            self.assertEqual(manifest['source']['date'], '20261201')
            self.assertEqual(set(manifest['source']['sha1']), set(SCHEMAS))
            self.assertGreater(manifest['sampled_edges_verified'], 0)
            graph_bytes = (artifact / 'graph.bin').read_bytes()
            self.assertEqual(manifest['graph_sha256'], hashlib.sha256(graph_bytes).hexdigest())

            # Verify graph.bin header matches sdow-packed-v3 (SDW3).
            self.assertEqual(struct.unpack_from('<8sII', graph_bytes)[0], b'\0\0\0\0SDW3')

            # Verify metadata.sqlite schema and contents.
            with closing(sqlite3.connect(artifact / 'metadata.sqlite')) as meta:
                tables = {
                    row[0] for row in meta.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                indexes = {
                    row[0] for row in meta.execute("SELECT name FROM sqlite_master WHERE type='index'")
                }
                for table in ('pages', 'unicode_title_keys', 'packed_dataset_info', 'packed_graph_info', 'packed_source_info'):
                    self.assertIn(table, tables)
                self.assertIn('pages_title_hash_index', indexes)
                self.assertEqual(
                    meta.execute('SELECT dump_date FROM packed_source_info').fetchone(),
                    ('20261201',),
                )

            database = self.open_database(artifact)
            self.assertEqual(database.wikipedia_base, 'https://test.wikipedia.org')
            self.assertEqual(database.fetch_page('C'), (2, 'B', True))
            self.assertEqual(database.fetch_page_title(6), 'E')
            self.assertEqual(database.fetch_page("O'Brien"), (5, "O'Brien", False))
            self.assertEqual(database.fetch_page('Backslash\\Name'), (9, 'Backslash\\Name', False))
            self.assertEqual(database.fetch_page('Line\nBreak'), (10, 'Line\nBreak', False))
            self.assertEqual(database.fetch_page('école'), (11, 'École', False))
            with self.assertRaises(ValueError):
                database.fetch_page('E')
            self.assertEqual(database.compute_shortest_paths(1, 5), [[1, 2, 5]])
            self.assertEqual(database.compute_shortest_paths(5, 1), [])
            self.assertEqual(database.compute_shortest_paths(1, 1), [[1]])

            # Checksum verification failure on graph.bin corruption.
            graph_file = artifact / 'graph.bin'
            graph_file.write_bytes(graph_bytes[:24] + bytes([graph_bytes[24] ^ 1]) + graph_bytes[25:])
            with mock.patch.dict(os.environ, {'SDOW_VERIFY_GRAPH': '1'}):
                with self.assertRaisesRegex(ValueError, 'checksum'):
                    self.open_database(artifact)
            graph_file.write_bytes(graph_bytes)

            # Metadata node count mismatch is rejected.
            with closing(sqlite3.connect(artifact / 'metadata.sqlite')) as meta, meta:
                meta.execute('UPDATE packed_graph_info SET nodes = nodes + 1')
            with self.assertRaisesRegex(ValueError, 'do not match'):
                self.open_database(artifact)

    def test_interwiki_redirects_and_chains_are_not_local_graph_vertices(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            records = {
                'page': (
                    "(1,0,'A',0),(2,0,'B',0),(3,0,'External',1),(4,0,'Via_external',1),"
                    "(5,0,'Good',0),(6,0,'Local',1),(7,0,'Null_local',1),(8,0,'Empty_local',1),"
                    "(9,0,'Deep_external',1),(10,0,'External_missing',1)"
                ),
                'redirect': (
                    "(3,0,'B','wikt',''),(4,0,'External','',''),(6,0,'Good','','section'),"
                    "(7,0,'Good',NULL,NULL),(8,0,'Good','',''),(9,0,'Via_external','',''),"
                    "(10,0,'Missing','wikt','')"
                ),
                'linktarget': (
                    "(11,0,'A'),(12,0,'B'),(13,0,'External'),(14,0,'Via_external'),"
                    "(15,0,'Good'),(16,0,'Local'),(17,0,'Null_local'),(18,0,'Empty_local'),"
                    "(19,0,'Deep_external'),(20,0,'External_missing')"
                ),
                'pagelinks': (
                    '(1,0,13),(1,0,14),(1,0,19),(3,0,11),(4,0,11),'
                    '(1,0,16),(1,0,17),(1,0,18),(1,0,20),(2,0,15)'
                ),
            }
            # Chain longer than 100 hops reaching an interwiki target must still be excluded.
            for page_id in range(11, 117):
                records['page'] += f",({page_id},0,'Chain_{page_id}',1)"
                destination = 'External' if page_id == 11 else f'Chain_{page_id - 1}'
                records['redirect'] += f",({page_id},0,'{destination}','','')"
            records['linktarget'] += ",(21,0,'Chain_116')"
            records['pagelinks'] += ',(1,0,21)'

            source = write_dump(root / 'input', records)
            output = root / 'packed'
            run_build(source, output)

            database = self.open_database(output)
            self.assertEqual(
                database.sdow_conn.execute('SELECT target_id FROM pages WHERE title = ?', ('External',)).fetchone(),
                (None,),
            )
            self.assertEqual(
                database.sdow_conn.execute('SELECT target_id FROM pages WHERE title = ?', ('Local',)).fetchone(),
                (5,),
            )
            self.assertEqual(database.fetch_page('Local'), (5, 'Good', True))
            for title in ('External', 'Via external', 'Deep external', 'External missing', 'Chain 116'):
                with self.subTest(title=title), self.assertRaises(ValueError):
                    database.fetch_page(title)
            self.assertEqual(database.compute_shortest_paths(1, 2), [])
            self.assertEqual(database.compute_shortest_paths(1, 5), [[1, 5]])

    def test_rejects_bad_inputs_and_disk_reserve(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            valid_records = {
                'page': "(1,0,'A',0),(2,0,'B',0)",
                'redirect': '',
                'linktarget': "(11,0,'B')",
                'pagelinks': '(1,0,11)',
            }
            source = write_dump(root / 'valid', valid_records)

            # Disk reserve abort.
            stopped_output = root / 'stopped'
            stopped = run_build(source, stopped_output, '--min-free-gib', '1000000000', check=False)
            self.assertNotEqual(stopped.returncode, 0)
            self.assertIn('disk reserve', stopped.stderr)
            self.assertFalse(stopped_output.exists())

            # Checksum mismatch in dump_manifest.json.
            (source / 'dump_manifest.json').write_text(json.dumps({'format': 'sdow-dump-v1', 'sha1': {}}))
            mismatch = run_build(source, root / 'mismatch', check=False)
            self.assertNotEqual(mismatch.returncode, 0)
            self.assertIn('checksum mismatch', mismatch.stderr)

            # Invalid wiki name in dump_manifest.json.
            checksums = write_dump_manifest(source, wiki='bad/wiki!')
            invalid_wiki = run_build(source, root / 'badwiki', check=False)
            self.assertNotEqual(invalid_wiki.returncode, 0)
            (source / 'dump_manifest.json').unlink()

            # Empty namespace-0 page dump.
            empty_pages = write_dump(root / 'empty_pages', {
                **valid_records,
                'page': "(1,1,'TalkOnly',0)",
            })
            res = run_build(empty_pages, root / 'empty_out', check=False)
            self.assertNotEqual(res.returncode, 0)

            # Missing rd_interwiki column / wrong schema.
            bad_redirect_schema = {**SCHEMAS, 'redirect': ('rd_from', 'rd_namespace', 'rd_title')}
            bad_redirect = write_dump(root / 'bad_redirect', valid_records, schemas=bad_redirect_schema)
            res = run_build(bad_redirect, root / 'bad_redirect_out', check=False)
            self.assertNotEqual(res.returncode, 0)

            # Malformed SQL values.
            bad_sql = write_dump(root / 'bad_sql', {
                **valid_records,
                'pagelinks': '(1,0,11),(broken)',
            })
            res = run_build(bad_sql, root / 'bad_sql_out', check=False)
            self.assertNotEqual(res.returncode, 0)

            _ = checksums

    def test_external_merge_and_empty_graph(self):
        from sdow.packed_graph import PackedGraph
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Multi-edge dump with tiny chunk/fan-in settings to exercise external merge paths.
            source = write_dump(root / 'multi_source', {
                'page': "(1,0,'A',0),(2,0,'B',0),(3,0,'C',0),(4,0,'D',0),(5,0,'E',0)",
                'redirect': '',
                'linktarget': "(10,0,'A'),(20,0,'B'),(30,0,'C'),(40,0,'D'),(50,0,'E')",
                'pagelinks': '(5,0,10),(4,0,20),(3,0,10),(2,0,50),(1,0,40),(5,0,10),(3,0,20),(1,0,20)',
            })
            output = root / 'multi_out'
            env = dict(
                os.environ,
                SDOW_EDGE_SORT_CHUNK_KEYS='2',
                SDOW_EDGE_SORT_FAN_IN='2',
                SDOW_PACK_CHUNK_KEYS='2',
            )
            subprocess.run(
                [sys.executable, str(ROOT / 'scripts/build_wikipedia_graph.py'), str(source), str(output)],
                cwd=ROOT,
                env=env,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            graph = PackedGraph(output / 'graph.bin')
            try:
                self.assertEqual(graph.edges, 7)
                self.assertEqual({k: list(v) for k, v in graph.fetch_outgoing_links([1, 2, 3, 4, 5])}, {
                    1: [2, 4], 2: [5], 3: [1, 2], 4: [2], 5: [1],
                })
                self.assertEqual({k: list(v) for k, v in graph.fetch_incoming_links([1, 2, 3, 4, 5])}, {
                    1: [3, 5], 2: [1, 3, 4], 4: [1], 5: [2],
                })
            finally:
                graph.close()

            # Valid pages with zero edges.
            empty_edges_src = write_dump(root / 'zero_edges_source', {
                'page': "(10,0,'Alpha',0),(20,0,'Beta',0)",
                'redirect': '',
                'linktarget': "(1,0,'Beta')",
                'pagelinks': '',
            })
            empty_edges_out = root / 'zero_edges_out'
            run_build(empty_edges_src, empty_edges_out, check=True)
            manifest = json.loads((empty_edges_out / 'manifest.json').read_text())
            self.assertEqual(manifest['edges'], 0)
            self.assertEqual(manifest['nodes_in_id_range'], 21)
            self.assertEqual(manifest['sampled_edges_verified'], 0)
            graph = PackedGraph(empty_edges_out / 'graph.bin')
            try:
                self.assertEqual(graph.edges, 0)
                self.assertEqual({k: list(v) for k, v in graph.fetch_outgoing_links([10, 20])}, {})
            finally:
                graph.close()


if __name__ == '__main__':
    unittest.main()
