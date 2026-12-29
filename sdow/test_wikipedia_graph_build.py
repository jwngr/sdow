import gzip
import hashlib
import fcntl
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__:
    from ._test_support import search_worker
else:
    from _test_support import search_worker

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class PipelineTest(unittest.TestCase):
    def test_fast_lookup_resolution_and_missing_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'input'
            source.mkdir()
            records = {
                'page': "(1,0,'A',0),(2,0,'B',0),(3,0,'R',1),(4,0,'S',1),(5,0,'Cycle1',1),(6,0,'Cycle2',1),(7,0,'Broken',1),(8,0,'External',1),(9,0,'ViaExternal',1)",
                'redirect': "(3,0,'S',NULL),(4,0,'B',NULL),(5,0,'Cycle2',NULL),(6,0,'Cycle1',NULL),(7,0,'Missing',NULL),(8,0,'B','wikt'),(9,0,'External',NULL)",
                'linktarget': "(11,0,'A'),(12,0,'B'),(13,0,'R'),(14,0,'Cycle1'),(15,0,'Broken'),(16,0,'External'),(17,0,'ViaExternal'),(18,0,'Missing')",
                'pagelinks': '(1,0,13),(3,0,12),(3,0,13),(1,0,14),(1,0,15),(1,0,16),(1,0,17),(1,0,18),(1,0,999),(999,0,11),(0,0,11),(1,0,0),(2,1,11)',
            }
            from sdow.wikipedia_dump import SCHEMAS
            for name, data in records.items():
                with gzip.open(source / f'{name}.sql.gz', 'wt') as f:
                    f.write(f'CREATE TABLE `{name}` (\n')
                    for column in SCHEMAS[name]:
                        f.write(f'`{column.decode()}` int,\n')
                    f.write(f') ENGINE=x;\nINSERT INTO `{name}` VALUES {data};\n')
            for mode in ('stream', 'fast'):
                subprocess.run([sys.executable, '-m', 'sdow.wikipedia_dump', mode, str(source), str(root / mode)], cwd=ROOT, check=True)
                self.assertEqual((root / mode / 'edges.tsv').read_text(), '1\t2\n1\t5\n1\t7\n2\t2\n')

    @classmethod
    def setUpClass(cls):
        cls.worker = search_worker()
        cls.env_patch = mock.patch.dict(os.environ, {'SDOW_RUST_SEARCH_BINARY': str(cls.worker)})
        cls.env_patch.start()

    @classmethod
    def tearDownClass(cls):
        cls.env_patch.stop()

    def test_binary_external_sort_multirun_and_truncation(self):
        import random
        from sdow.edge_sort import executable, sort_process
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            executable(work)
            rng = random.Random(56)
            keys = [(rng.randrange(16) << 32) | rng.randrange(17) for _ in range(257)]
            data = b''.join(struct.pack('<Q', k) for k in keys)
            for chunk, fan_in in (('5', '3'), ('4', '64')):
                with mock.patch.dict(os.environ, {'SDOW_EDGE_SORT_CHUNK_KEYS': chunk, 'SDOW_EDGE_SORT_FAN_IN': fan_in}):
                    for direction in ('forward', 'reverse'):
                        process = sort_process(work, direction, subprocess.PIPE, subprocess.PIPE)
                        output, _ = process.communicate(data)
                        self.assertEqual(process.returncode, 0)
                        result = [x[0] for x in struct.iter_unpack('<Q', output)]
                        expected = sorted(set(keys if direction == 'forward' else [((k & 0xffffffff) << 32) | (k >> 32) for k in keys]))
                        self.assertEqual(result, expected)
                    process = sort_process(work, 'forward', subprocess.PIPE, subprocess.PIPE)
                    process.communicate(data + b'X')
                    self.assertNotEqual(process.returncode, 0)

    def test_binary_packer_matches_text_on_larger_graph(self):
        import random, sqlite3
        from sdow.pack_graph import pack, pack_binary
        rng = random.Random(712)
        keys = sorted({(rng.randrange(1, 5000) << 32) | rng.randrange(1, 5000) for _ in range(30000)})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text_work = root/'text'; binary_work = root/'binary'
            text_work.mkdir(); binary_work.mkdir()
            for work in (text_work, binary_work):
                with sqlite3.connect(work/'stage.sqlite') as db:
                    db.execute('CREATE TABLE pages(id INTEGER PRIMARY KEY)')
                    db.execute('INSERT INTO pages VALUES (4999)')
            (text_work/'edges.tsv').write_text(''.join(f'{key >> 32}\t{key & 0xffffffff}\n' for key in keys))
            (binary_work/'edges.bin').write_bytes(b''.join(struct.pack('<Q', key) for key in keys))
            pack(text_work)
            with mock.patch.dict(os.environ, {'SDOW_EDGE_SORT_CHUNK_KEYS':'250', 'SDOW_EDGE_SORT_FAN_IN':'4'}):
                pack_binary(binary_work)
            self.assertEqual((binary_work/'graph.bin').read_bytes(), (text_work/'graph.bin').read_bytes())

    def test_sparse_groups_and_multibyte_deltas(self):
        from contextlib import closing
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
            result = subprocess.run([self.worker, path], input='0 16448\n128 64\n', text=True,
                                    capture_output=True, check=True, timeout=10)
            self.assertEqual(result.stdout.splitlines(), ['READY', '[[0, 64, 16448], [0, 63, 16448]]', '[]'])

    def test_dense_ids_preserve_gaps_and_path_order(self):
        from contextlib import closing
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
                self.assertEqual([(v, list(row)) for v, row in graph.fetch_incoming_links([70000])],
                                 [(70000, [63, 30000])])
            result = subprocess.run([self.worker, path], input='0 70000\n1 70000\n79999 79999\n',
                                    text=True, check=True, capture_output=True, timeout=10)
            self.assertEqual(result.stdout.splitlines(), ['READY', '[[0, 30000, 70000], [0, 63, 70000]]',
                                                          '[]', '[[79999]]'])
            good = path.read_bytes()
            for invalid in (good[:19], good[:16] + struct.pack('<I', 80001) + good[20:]):
                path.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    PackedGraph(path)
                self.assertNotEqual(subprocess.run([self.worker, path], input=b'', capture_output=True).returncode, 0)
            # Reject even an inversion outside the probes for an unrelated endpoint.
            for ids in [(0, 0, 30000, 70000), (75, 63, 30000, 70000), (0, 63, 30000, 80000)]:
                path.write_bytes(good[:20] + struct.pack('<4I', *ids) + good[36:])
                with self.assertRaisesRegex(ValueError, 'Invalid dense page IDs'):
                    PackedGraph(path)
                result = subprocess.run([self.worker, path], input=b'', capture_output=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(b'READY', result.stdout)

    def test_rejects_invalid_sparse_graphs(self):
        from contextlib import closing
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
            # A missing bitmap bit must not turn the only edge into a no-path result.
            for offset, value in [(13, 0), (13, 4), (8, 128), (8, 2), (9, 1), (25, 2)]:
                corrupt = bytearray(block)
                corrupt[offset] = value
                path.write_bytes(header + corrupt + reverse)
                with closing(PackedGraph(path)) as graph, self.assertRaises(ValueError):
                    for _, ids in graph.fetch_outgoing_links([0]):
                        list(ids)
                # A tie expands backward, so corrupt the reverse block for the worker.
                corrupt = bytearray(reverse)
                corrupt[offset] = value
                path.write_bytes(header + block + corrupt)
                result = subprocess.run([self.worker, path], input=b'0 1\n', capture_output=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)

    def test_sample_validation_rejects_extra_bytes_after_matching_link(self):
        from contextlib import closing
        from scripts.assemble_wikipedia_graph import validate_samples
        from sdow.packed_graph import MAGIC, PackedGraph
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / 'edges.tsv').write_text('0\t1\n')
            path = work / 'graph.bin'
            # The reverse list claims one link but contains an extra zero.
            path.write_bytes(struct.pack('<8sII', MAGIC, 2, 1)
                             + struct.pack('<IIBIQIII', 1, 1, 1, 0, 1, 0, 1, 1)
                             + struct.pack('<II2BIQIII', 2, 1, 0, 0, 0, 2, 0, 1, 2))
            with closing(PackedGraph(path)) as graph, self.assertRaisesRegex(ValueError, 'link count'):
                validate_samples(work, graph)

    def test_packed_graph_reads_both_offset_widths(self):
        from sdow.packed_graph import PackedGraph
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'graph.bin'
            for width in ('I', 'Q'):
                with self.subTest(width=width):
                    file.write_bytes(struct.pack('<II', 3, 2) +
                                     struct.pack(f'<4{width}2I', 0, 1, 2, 2, 1, 2) +
                                     struct.pack(f'<4{width}2I', 0, 0, 1, 2, 0, 1))
                    graph = PackedGraph(file)
                    try:
                        self.assertEqual(graph.fetch_outgoing_links_count([0, 1]), 2)
                        self.assertEqual([(node, list(ids)) for node, ids in graph.fetch_incoming_links([1, 2])],
                                         [(1, [0]), (2, [1])])
                    finally:
                        graph.close()

    def test_packed_graph_rejects_truncation_and_bad_offsets(self):
        from sdow.packed_graph import PackedGraph
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'graph.bin'
            file.write_bytes(b'123')
            with self.assertRaises(ValueError): PackedGraph(file)
            file.write_bytes(struct.pack('<II', 1, 0) + struct.pack('<QQ', 1, 0) + struct.pack('<QQ', 0, 0))
            with self.assertRaises(ValueError): PackedGraph(file)
            file.write_bytes(struct.pack('<II', 1, 1) + struct.pack('<QQI', 0, 1, 1) + struct.pack('<QQI', 0, 1, 0))
            graph = PackedGraph(file)
            try:
                with self.assertRaisesRegex(ValueError, 'invalid page ID'):
                    for _, ids in graph.fetch_outgoing_links([0]): list(ids)
            finally:
                graph.close()

    def test_quoted_sql_values(self):
        from sdow.wikipedia_dump import rows
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'linktarget.sql.gz'
            with gzip.open(source, 'wb') as f:
                f.write(b"CREATE TABLE `linktarget` (\n  `lt_id` integer,\n  `lt_namespace` integer,\n  `lt_title` text\n) ENGINE=x;\nINSERT INTO `linktarget` VALUES\n(1,0,'a),('),(2,0,'O\\'Brien'),(3,0,'slash\\\\name');\n")
            self.assertEqual(list(rows(source)), [[b'1', b'0', b'a),('], [b'2', b'0', b"O'Brien"], [b'3', b'0', b'slash\\name']])

    def test_unexpected_schema_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'input'
            source.mkdir()
            with gzip.open(source / 'page.sql.gz', 'wt') as f:
                f.write('CREATE TABLE `page` (\n  `unexpected` int\n) ENGINE=InnoDB;\nINSERT INTO `page` VALUES\n(1);\n')
            result = subprocess.run([sys.executable, '-m', 'sdow.wikipedia_dump', 'stream', str(source), str(Path(tmp) / 'out')], cwd=ROOT, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Unexpected schema', result.stderr)

    def test_unterminated_pagelinks_insert_is_rejected_by_each_build_mode(self):
        from sdow.wikipedia_dump import SCHEMAS
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'input'
            source.mkdir()
            records = {
                'page': "INSERT INTO `page` VALUES (1,0,'A',0),(2,0,'B',0);\n",
                'redirect': '',
                'linktarget': "INSERT INTO `linktarget` VALUES (1,0,'B');\n",
            }
            pagelinks_header = 'INSERT INTO `pagelinks` VALUES '
            for case, tail in {
                'end-of-file': '',
                'next-insert': pagelinks_header + '(1,0,1);\n',
            }.items():
                with self.subTest(case=case):
                    records['pagelinks'] = pagelinks_header + '(1,0,1),\n' + tail
                    for table, data in records.items():
                        with gzip.open(source / f'{table}.sql.gz', 'wt') as f:
                            f.write(f'CREATE TABLE `{table}` (\n')
                            for column in SCHEMAS[table]:
                                f.write(f'  `{column.decode()}` integer,\n')
                            f.write(') ENGINE=InnoDB;\n')
                            f.write(data)

                    for mode in ('stream', 'fast', 'binary'):
                        with self.subTest(mode=mode):
                            output = root / f'{case}-{mode}'
                            if mode == 'binary':
                                command = [str(ROOT / 'scripts/build_wikipedia_graph.py'), str(source), str(output), '--binary-edges']
                            else:
                                command = ['-m', 'sdow.wikipedia_dump', mode, str(source), str(output)]
                            result = subprocess.run([sys.executable, *command], cwd=ROOT, capture_output=True, text=True)
                            self.assertNotEqual(result.returncode, 0)
                            self.assertIn('Unterminated SQL INSERT', result.stderr)
                            self.assertIn('pagelinks.sql.gz', result.stderr)
                            if mode == 'binary':
                                self.assertFalse(output.exists())

    def test_interwiki_redirects_and_chains_are_not_local_graph_vertices(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'input'
            source.mkdir()
            records = {
                'page': "(1,0,'A',0),(2,0,'B',0),(3,0,'External',1),(4,0,'Via_external',1),(5,0,'Good',0),(6,0,'Local',1),(7,0,'Null_local',1),(8,0,'Empty_local',1),(9,0,'Deep_external',1),(10,0,'External_missing',1)",
                'redirect': "(3,0,'B','wikt',''),(4,0,'External','',''),(6,0,'Good','','section'),(7,0,'Good',NULL,NULL),(8,0,'Good','',''),(9,0,'Via_external','',''),(10,0,'Missing','wikt','')",
                'linktarget': "(11,0,'A'),(12,0,'B'),(13,0,'External'),(14,0,'Via_external'),(15,0,'Good'),(16,0,'Local'),(17,0,'Null_local'),(18,0,'Empty_local'),(19,0,'Deep_external'),(20,0,'External_missing')",
                'pagelinks': '(1,0,13),(1,0,14),(1,0,19),(3,0,11),(4,0,11),(1,0,16),(1,0,17),(1,0,18),(1,0,20),(2,0,15)',
            }
            # A chain longer than the ordinary 100-hop resolution limit must
            # still be excluded if it eventually reaches an interwiki target.
            for page_id in range(11, 117):
                records['page'] += f",({page_id},0,'Chain_{page_id}',1)"
                destination = 'External' if page_id == 11 else f'Chain_{page_id - 1}'
                records['redirect'] += f",({page_id},0,'{destination}','','')"
            records['linktarget'] += ",(21,0,'Chain_116')"
            records['pagelinks'] += ',(1,0,21)'
            schemas = {
                'page': ('page_id', 'page_namespace', 'page_title', 'page_is_redirect'),
                'redirect': ('rd_from', 'rd_namespace', 'rd_title', 'rd_interwiki', 'rd_fragment'),
                'linktarget': ('lt_id', 'lt_namespace', 'lt_title'),
                'pagelinks': ('pl_from', 'pl_from_namespace', 'pl_target_id'),
            }
            for name, data in records.items():
                with gzip.open(source / f'{name}.sql.gz', 'wt') as f:
                    f.write(f'CREATE TABLE `{name}` (\n')
                    for column in schemas[name]: f.write(f'  `{column}` integer,\n')
                    f.write(f') ENGINE=InnoDB;\nINSERT INTO `{name}` VALUES {data};\n')

            for mode in ('stream', 'fast'):
                subprocess.run([sys.executable, '-m', 'sdow.wikipedia_dump', mode, str(source), str(root / mode)], cwd=ROOT, check=True)
                self.assertEqual((root / mode / 'redirects.tsv').read_text(), '6\t5\n7\t5\n8\t5\n')
                self.assertEqual((root / mode / 'edges.tsv').read_text(), '1\t5\n2\t5\n')
            output = root / 'packed'
            guard = ROOT / 'scripts/build_wikipedia_graph.py'
            subprocess.run([sys.executable, str(guard), str(source), str(output), '--binary-edges'], check=True)
            from sdow.database import Database
            database = Database(str(output / 'metadata.sqlite'), str(output / 'searches.sqlite'), str(output / 'graph.bin'))
            try:
                self.assertEqual(database.sdow_conn.execute('SELECT target_id FROM pages WHERE title = ?', ('External',)).fetchone(), (None,))
                self.assertEqual(database.sdow_conn.execute('SELECT target_id FROM pages WHERE title = ?', ('Local',)).fetchone(), (5,))
                self.assertEqual(database.fetch_page('Local'), (5, 'Good', True))
                for title in ('External', 'Via external', 'Deep external', 'External missing', 'Chain 116'):
                    with self.subTest(title=title), self.assertRaises(ValueError):
                        database.fetch_page(title)
                self.assertEqual(database.compute_shortest_paths(1, 2), [])
                self.assertEqual(database.compute_shortest_paths(1, 5), [[1, 5]])
            finally:
                database.rust_search.close()
                database.sdow_conn.close()
                database.searches_conn.close()

    def test_unicode_titles_in_new_and_legacy_metadata(self):
        import sqlite3
        from contextlib import closing

        from scripts.assemble_wikipedia_graph import create_metadata
        from sdow.database import Database
        from sdow.pack_graph import pack

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            with closing(sqlite3.connect(work / 'stage.sqlite')) as stage, stage:
                stage.executescript('''
                    CREATE TABLE pages (id INTEGER PRIMARY KEY, title BLOB, is_redirect INTEGER);
                    CREATE TABLE redirects (src INTEGER PRIMARY KEY, dst INTEGER);
                    INSERT INTO redirects VALUES (5, 1), (8, 1), (4, 1);
                ''')
                stage.executemany('INSERT INTO pages VALUES (?, ?, ?)', [
                    (1, 'École'.encode(), 0),
                    (2, 'école'.encode(), 0),
                    (3, 'Straße'.encode(), 0),
                    (4, b'Strasse', 0),
                    (5, 'Établissement_scolaire'.encode(), 1),
                    (6, 'Öffentlich'.encode(), 1),
                    (7, 'Fußweg'.encode(), 0),
                    (8, 'Maße'.encode(), 1),
                    (9, b'Masse', 0),
                ])
            (work / 'edges.tsv').write_text('1\t2\n')
            pack(work)
            graph = work / 'graph.bin'
            searches = work / 'searches.sqlite'
            searches.touch()
            create_metadata(work, 'enwiki')
            metadata_path = work / 'metadata.sqlite'
            with closing(sqlite3.connect(metadata_path)) as metadata, metadata:
                self.assertEqual(metadata.execute('SELECT is_redirect, target_id FROM pages WHERE id = 4').fetchone(), (0, 1))
                metadata.execute('CREATE TABLE packed_graph_info (nodes INTEGER, edges INTEGER)')
                metadata.execute('INSERT INTO packed_graph_info VALUES (10, 1)')
                plan = metadata.execute(
                    'EXPLAIN QUERY PLAN SELECT page_id FROM unicode_title_keys WHERE title_key = ?',
                    ('école',),
                ).fetchall()
                self.assertIn('SEARCH unicode_title_keys USING PRIMARY KEY', str(plan))

            def open_database():
                database = Database(str(metadata_path), str(searches), str(graph))
                self.addCleanup(database.searches_conn.close)
                self.addCleanup(database.sdow_conn.close)
                self.addCleanup(database.rust_search.close)
                return database

            database = open_database()
            self.assertEqual(database.fetch_page('école'), (2, 'école', False))
            self.assertEqual(database.fetch_page('ÉCOLE'), (1, 'École', False))
            self.assertEqual(database.fetch_page('STRASSE'), (4, 'Strasse', False))
            self.assertEqual(database.fetch_page('Straße'), (3, 'Straße', False))
            self.assertEqual(database.fetch_page('Maße'), (1, 'École', True))
            self.assertEqual(database.fetch_page('FUSSWEG'), (7, 'Fußweg', False))
            self.assertEqual(database.fetch_page('établissement scolaire'), (1, 'École', True))
            with self.assertRaises(ValueError):
                database.fetch_page('öffentlich')

            with closing(sqlite3.connect(metadata_path)) as metadata, metadata:
                # Simulate a key produced by a different Unicode version.
                metadata.execute('UPDATE unicode_title_keys SET title_key = ? WHERE page_id = 1',
                                 ('École',))
            self.assertEqual(open_database().fetch_page('École'), (1, 'École', False))

            with closing(sqlite3.connect(metadata_path)) as metadata, metadata:
                metadata.execute('DROP INDEX pages_title_hash_index')
            with self.assertRaisesRegex(ValueError, 'compact title index'):
                open_database()

            # Restore the previous pages and redirects schema from the same inputs.
            with closing(sqlite3.connect(metadata_path)) as metadata, metadata:
                metadata.execute('ATTACH DATABASE ? AS source', (str(work / 'stage.sqlite'),))
                metadata.executescript('''
                    DROP TABLE pages;
                    CREATE TABLE pages(id INTEGER PRIMARY KEY, title TEXT, is_redirect INTEGER);
                    INSERT INTO pages SELECT id, CAST(title AS TEXT), is_redirect FROM source.pages;
                    CREATE INDEX pages_title_index ON pages(title COLLATE NOCASE);
                    CREATE TABLE redirects(source_id INTEGER PRIMARY KEY, target_id INTEGER);
                    INSERT INTO redirects SELECT src, dst FROM source.redirects;
                ''')
            legacy_unicode = open_database()
            self.assertEqual(legacy_unicode.fetch_page('établissement scolaire'), (1, 'École', True))
            self.assertEqual(legacy_unicode.fetch_page('FUSSWEG'), (7, 'Fußweg', False))
            with self.assertRaises(ValueError):
                legacy_unicode.fetch_page('Öffentlich')
            with closing(sqlite3.connect(metadata_path)) as metadata, metadata:
                metadata.execute('DROP TABLE unicode_title_keys')
            legacy_database = open_database()
            self.assertEqual(legacy_database.fetch_page('Maße'), (1, 'École', True))
            self.assertEqual(legacy_database.fetch_page('strasse'), (4, 'Strasse', False))
            self.assertEqual(legacy_database.fetch_page('École'), (1, 'École', False))
            with self.assertRaises(ValueError):
                legacy_database.fetch_page('établissement scolaire')

    def test_redirect_schema_requires_interwiki_field(self):
        from sdow.wikipedia_dump import rows
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'redirect.sql.gz'
            with gzip.open(path, 'wt') as f:
                f.write("CREATE TABLE `redirect` (\n  `rd_from` int,\n  `rd_namespace` int,\n  `rd_title` int\n) ENGINE=x;\nINSERT INTO `redirect` VALUES\n(1,0,'B');\n")
            with self.assertRaisesRegex(ValueError, 'Unexpected schema'):
                list(rows(path))

    def test_chains_cycles_escaped_titles_and_edges(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'input'
            source.mkdir()
            records = {
                'page': "(1,0,'A',0),(2,0,'B',0),(3,0,'C',1),(4,0,'D',1),(5,0,'O\\'Brien',0),(6,0,'E',1),(7,0,'F',1),(8,1,'Other',0)",
                'redirect': "(3,0,'D',NULL,NULL),(4,0,'B',NULL,NULL),(6,0,'F',NULL,NULL),(7,0,'E',NULL,NULL)",
                'linktarget': "(11,0,'A'),(12,0,'B'),(13,0,'C'),(15,0,'O\\'Brien'),(16,1,'Other'),(17,0,'Missing')",
                'pagelinks': '(1,0,13),(1,0,12),(3,0,15),(5,0,15),(8,1,11),(1,0,17),(1,0,16)',
            }
            schemas = {
                'page': ('page_id', 'page_namespace', 'page_title', 'page_is_redirect'),
                'redirect': ('rd_from', 'rd_namespace', 'rd_title', 'rd_interwiki', 'rd_fragment'),
                'linktarget': ('lt_id', 'lt_namespace', 'lt_title'),
                'pagelinks': ('pl_from', 'pl_from_namespace', 'pl_target_id'),
            }
            for name, data in records.items():
                with gzip.open(source / f'{name}.sql.gz', 'wt') as f:
                    f.write(f'CREATE TABLE `{name}` (\n')
                    for column in schemas[name]: f.write(f'  `{column}` integer,\n')
                    # A pagelinks schema with an indented closing parenthesis must still
                    # yield all edges in both the regular and packed build paths.
                    indent = '  ' if name == 'pagelinks' else ''
                    f.write(f'{indent}) ENGINE=InnoDB;\n')
                    f.write(f'INSERT INTO `{name}` VALUES\n{data};\n')
            for mode in ('stream', 'fast'):
                subprocess.run([sys.executable, '-m', 'sdow.wikipedia_dump', mode, str(source), str(root / mode)], cwd=ROOT, check=True)
                self.assertEqual((root / mode / 'edges.tsv').read_text(), '1\t2\n2\t5\n')
                self.assertEqual((root / mode / 'redirects.tsv').read_text(), '3\t2\n4\t2\n')
            subprocess.run([sys.executable, '-m', 'sdow.pack_graph', str(root / 'stream')], cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
            data = (root / 'stream' / 'graph.bin').read_bytes()
            self.assertEqual(struct.unpack_from('<8s6I', data), (b'\0\0\0\0SDW3', 8, 2, 3, 1, 2, 5))
            # Each block has two one-byte lists, one group and two index entries.
            block = struct.Struct('<II2BIQ5I')
            self.assertEqual(block.unpack_from(data, 32), (2, 2, 1, 2, 0, 3, 0, 1, 1, 1, 2))
            self.assertEqual(block.unpack_from(data, 32 + block.size), (2, 2, 0, 1, 0, 6, 0, 1, 1, 1, 2))
            # The optional binary sorter and direct forward packer must publish
            # the exact same graph as the established text pipeline.
            binary_artifact = root / 'binary-artifact'
            subprocess.run([sys.executable, str(ROOT / 'scripts/build_wikipedia_graph.py'), str(source), str(binary_artifact), '--binary-edges'], check=True, stdout=subprocess.DEVNULL)
            self.assertEqual((binary_artifact / 'graph.bin').read_bytes(), data)
            self.assertEqual(json.loads((binary_artifact / 'manifest.json').read_text())['sampled_edges_verified'], 2)
            # Exercise the published artifact through the backend's actual database API.
            artifact = root / 'artifact'
            subprocess.run([sys.executable, str(ROOT / 'scripts/build_wikipedia_graph.py'), str(source), str(artifact)], check=True, stdout=subprocess.DEVNULL)
            self.assertTrue((artifact/'build_stats.json').is_file())
            self.assertGreater(json.loads((artifact/'manifest.json').read_text())['sampled_edges_verified'], 0)
            from sdow.database import Database
            with mock.patch.dict(os.environ, {'SDOW_RUST_SEARCH_BINARY': ''}):
                with self.assertRaisesRegex(ValueError, 'Rust worker'):
                    Database(str(artifact/'metadata.sqlite'), str(artifact/'searches.sqlite'), str(artifact/'graph.bin'))
            database = Database(str(artifact/'metadata.sqlite'), str(artifact/'searches.sqlite'), str(artifact/'graph.bin'))
            self.assertEqual(database.fetch_page('C'), (2, 'B', True))
            self.assertEqual(database.fetch_page_title(6), 'E')
            with self.assertRaises(ValueError): database.fetch_page('E')
            self.assertEqual(database.compute_shortest_paths(1, 5), [[1, 2, 5]])
            self.assertEqual(database.compute_shortest_paths(5, 1), [])
            self.assertEqual(database.compute_shortest_paths(1, 1), [[1]])
            with mock.patch.dict(os.environ, {'SDOW_DATABASE': str(artifact/'metadata.sqlite'), 'SDOW_SEARCHES_DATABASE': str(artifact/'searches.sqlite'), 'SDOW_GRAPH_PATH': str(artifact/'graph.bin')}):
                from sdow import server
                with mock.patch.object(server.google.cloud.logging, 'Client') as cloud_client, mock.patch.object(server.google.cloud.logging.handlers, 'setup_logging') as setup_logging:
                    handler = cloud_client.return_value.get_default_handler.return_value
                    handler.filters = []
                    self.assertIs(server.load_app('prod'), server.app)
                    setup_logging.assert_called_once_with(handler)
                    self.assertIsInstance(handler.filters[0], server.RemoveRequestMetadata)
                from werkzeug.exceptions import BadRequest
                client = server.app.test_client()
                with mock.patch.object(server.logging, 'error') as error_log:
                    missing = client.get('/missing')
                    self.assertEqual(missing.status_code, 404)
                    wrong_method = client.get('/paths')
                    self.assertEqual(wrong_method.status_code, 405)
                    self.assertIn('POST', wrong_method.headers['Allow'])
                    self.assertEqual(wrong_method.json['error'], 'Method Not Allowed')
                    with mock.patch.object(server.database, 'fetch_page', side_effect=BadRequest()):
                        bad_request = client.post('/paths', json={'source': 'A', 'target': 'B'})
                    self.assertEqual(bad_request.status_code, 400)
                    error_log.assert_not_called()
                with mock.patch.object(server.database, 'fetch_page', side_effect=RuntimeError('synthetic failure private-search')), mock.patch.object(server.logging, 'error') as error_log:
                    failed = server.app.test_client().post('/paths', json={'source': 'private-search', 'target': 'B'})
                    self.assertEqual(failed.status_code, 500)
                    self.assertEqual(error_log.call_args.args[0]['event'], 'internal_server_error')
                    self.assertNotIn('private-search', str(error_log.call_args))
                with mock.patch.object(server.database, 'fetch_page', side_effect=[(1, 'private-search', True), (2, 'other-private', False)]), mock.patch.object(server.database, 'compute_shortest_paths', return_value=[]), mock.patch.object(server.database, 'insert_result'), mock.patch.object(server.logging, 'info') as info_log:
                    empty = client.post('/paths', json={'source': 'private-search', 'target': 'other-private'})
                self.assertEqual(empty.status_code, 200)
                event = next(call.args[0] for call in info_log.call_args_list if call.args[0]['event'] == 'no_path_found')
                timing = info_log.call_args.args[0]
                self.assertEqual(timing['event'], 'search_timing')
                self.assertEqual(timing['outcome'], 'no_path')
                self.assertGreaterEqual(timing['total_ms'], 0)
                self.assertNotIn('private-search', str(timing))
                self.assertTrue(event['source_redirected'])
                self.assertFalse(event['target_redirected'])
                self.assertGreaterEqual(event['duration_ms'], 0)
                self.assertNotIn('private-search', str(event))
                self.assertNotIn('other-private', str(event))
                self.assertNotIn('source_id', event)
                self.assertNotIn('target_id', event)
                with mock.patch.object(server.logging, 'info') as timing_log:
                    measured = client.post('/paths', json={'source': 'A', 'target': "O'Brien"})
                timing = timing_log.call_args.args[0]
                self.assertEqual(measured.status_code, 200)
                self.assertEqual(timing['event'], 'search_timing')
                self.assertEqual(timing['outcome'], 'success')
                self.assertEqual(timing['path_count'], 1)
                self.assertEqual(timing['page_count'], 3)
                for key in ('total_ms', 'title_lookup_ms', 'worker_queue_ms', 'graph_search_ms', 'page_titles_ms'):
                    self.assertGreaterEqual(timing[key], 0)
                self.assertNotIn("O'Brien", str(timing))
                with mock.patch.object(server.database, 'fetch_page', side_effect=[(1, 'A', False), (2, 'B', False)]), mock.patch.object(server.database, 'compute_shortest_paths', return_value=[]), mock.patch.object(server.database, 'insert_result'), mock.patch.object(server.logging, 'info') as timing_log, mock.patch('flask_compress.flask_compress._compress_data', side_effect=RuntimeError('compression failed')), mock.patch.dict(server.app.config, {'COMPRESS_MIN_SIZE': 0}):
                    failed_response = client.post('/paths', json={'source': 'A', 'target': 'B'}, headers={'Accept-Encoding': 'gzip'})
                events = [call.args[0] for call in timing_log.call_args_list if call.args[0]['event'] == 'search_timing']
                self.assertEqual(failed_response.status_code, 500)
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]['status_code'], 500)
                self.assertEqual(events[0]['outcome'], 'error')
                with mock.patch.object(server.logging, 'info') as timing_log:
                    preflight = client.options('/paths', headers={'Origin': 'https://example.com', 'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': 'content-type'})
                self.assertEqual(preflight.status_code, 200)
                timing_log.assert_not_called()
                with mock.patch.object(server.database, 'fetch_page', side_effect=[(1, 'A', False), ValueError('private-title')]), mock.patch.object(server.logging, 'info') as timing_log:
                    missing_title = client.post('/paths', json={'source': 'A', 'target': 'private-title'})
                self.assertEqual(missing_title.status_code, 400)
                self.assertEqual(timing_log.call_args.args[0]['outcome'], 'error')
                self.assertGreaterEqual(timing_log.call_args.args[0]['title_lookup_ms'], 0)
                self.assertNotIn('private-title', str(timing_log.call_args))
                with mock.patch.object(server.logging, 'info') as timing_log:
                    invalid = client.post('/paths', json={'source': 'private-title'})
                self.assertEqual(invalid.status_code, 400)
                self.assertEqual(timing_log.call_args.args[0]['outcome'], 'error')
                self.assertNotIn('private-title', str(timing_log.call_args))
                with mock.patch('sdow.helpers.requests.get', side_effect=AssertionError('network used')):
                    response = server.app.test_client().post('/paths', json={'source': 'A', 'target': "O'Brien"})
                    def request(_):
                        return server.app.test_client().post('/paths', json={'source': 'A', 'target': "O'Brien"})
                    with ThreadPoolExecutor(max_workers=4) as workers:
                        responses = list(workers.map(request, range(12)))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json['paths'], [[1, 2, 5]])
                self.assertEqual(server.app.test_client().post('/paths', json={'source': 'A'}).status_code, 400)
                self.assertTrue(all(r.status_code == 200 and r.json['paths'] == [[1, 2, 5]] for r in responses))
                with mock.patch.dict(os.environ, {'SDOW_OFFLINE': '1'}), mock.patch('requests.Session', side_effect=AssertionError('network used')):
                    offline = server.app.test_client().post('/paths', json={'source': 'A', 'target': "O'Brien"})
                self.assertEqual(offline.status_code, 200)
                self.assertEqual(offline.json['paths'], [[1, 2, 5]])
                self.assertEqual(offline.json['pages']['5']['title'], "O'Brien")
                self.assertIn('%27', offline.json['pages']['5']['url'])
                server.database.rust_search.close()
                server.database.sdow_conn.close()
                server.database.searches_conn.close()
            environment = os.environ.copy()
            for key in ('SDOW_DATABASE', 'SDOW_GRAPH_PATH', 'SDOW_SEARCHES_DATABASE', 'SDOW_VERIFY_GRAPH'):
                environment.pop(key, None)
            environment.update(SDOW_DATA_DIR=str(artifact), SDOW_OFFLINE='1')
            command = "from sdow.server import app; r=app.test_client().post('/paths',json={'source':'A','target':\"O'Brien\"}); assert r.status_code==200 and r.json['paths']==[[1,2,5]]"
            subprocess.run([sys.executable, '-c', command], cwd=ROOT, env=environment, check=True)
            database.rust_search.close()
            database.sdow_conn.close()
            database.searches_conn.close()
            graph_file = artifact/'graph.bin'
            contents = graph_file.read_bytes()
            graph_file.write_bytes(contents[:24] + bytes([contents[24] ^ 1]) + contents[25:])
            with mock.patch.dict(os.environ, {'SDOW_VERIFY_GRAPH': '1'}):
                with self.assertRaisesRegex(ValueError, 'checksum'):
                    Database(str(artifact/'metadata.sqlite'), str(artifact/'searches.sqlite'), str(graph_file))
            graph_file.write_bytes(contents)
            import sqlite3
            with sqlite3.connect(artifact/'metadata.sqlite') as metadata:
                metadata.execute('UPDATE packed_graph_info SET nodes = nodes + 1')
            with self.assertRaisesRegex(ValueError, 'do not match'):
                Database(str(artifact/'metadata.sqlite'), str(artifact/'searches.sqlite'), str(artifact/'graph.bin'))
            checksums = {}
            for name in ('page', 'redirect', 'linktarget', 'pagelinks'):
                with (source/(name+'.sql.gz')).open('rb') as f:
                    checksums[name] = hashlib.file_digest(f, 'sha1').hexdigest()
            (source/'dump_manifest.json').write_text(json.dumps({'format': 'sdow-dump-v1', 'wiki': 'testwiki', 'date': '20261201', 'sha1': checksums}))
            staged_output = root/'staged'
            guard = str(ROOT / 'scripts/build_wikipedia_graph.py')
            subprocess.run([sys.executable, guard, str(source), str(staged_output), '--prepare-only'], check=True, stdout=subprocess.DEVNULL)
            self.assertFalse(staged_output.exists())
            prepared, = root.glob('.staged.partial-*')
            self.assertTrue((prepared/'checkpoint.json').is_file())
            checkpoint_path = prepared/'checkpoint.json'
            current_checkpoint = checkpoint_path.read_text()
            old_checkpoint = json.loads(current_checkpoint)
            old_checkpoint['format'] = 'sdow-prepared-v1'
            checkpoint_path.write_text(json.dumps(old_checkpoint))
            old = subprocess.run([sys.executable, str(ROOT / 'scripts/assemble_wikipedia_graph.py'), str(source), str(staged_output), '--resume-prepared', str(prepared)], capture_output=True, text=True)
            self.assertNotEqual(old.returncode, 0)
            self.assertIn('Prepared checkpoint does not match', old.stderr)
            checkpoint_path.write_text(current_checkpoint)
            with (prepared/'.build.lock').open('a+') as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = subprocess.run([sys.executable, str(ROOT / 'scripts/assemble_wikipedia_graph.py'), str(source), str(staged_output), '--resume-prepared', str(prepared)], capture_output=True, text=True)
                self.assertNotEqual(locked.returncode, 0)
                self.assertIn('already in use', locked.stderr)
            redirects_file = prepared/'redirects.tsv'
            original_redirects = redirects_file.read_bytes()
            redirects_file.write_bytes(original_redirects + b'bad')
            rejected = subprocess.run([sys.executable, str(ROOT / 'scripts/assemble_wikipedia_graph.py'), str(source), str(staged_output), '--resume-prepared', str(prepared)], capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn('checkpoint checksum mismatch', rejected.stderr)
            redirects_file.write_bytes(original_redirects)
            (prepared/'graph.bin').write_bytes(b'incomplete')
            subprocess.run([sys.executable, guard, str(source), str(staged_output), '--resume-prepared', str(prepared)], check=True, stdout=subprocess.DEVNULL)
            self.assertEqual((staged_output/'graph.bin').read_bytes(), contents)
            self.assertIn('prepare_seconds', json.loads((staged_output/'build_stats.json').read_text()))
            staged_db = Database(str(staged_output/'metadata.sqlite'), str(staged_output/'searches.sqlite'), str(staged_output/'graph.bin'))
            self.assertEqual(staged_db.wikipedia_base, 'https://test.wikipedia.org')
            staged_db.rust_search.close()
            staged_db.sdow_conn.close()
            staged_db.searches_conn.close()
            staged_output2 = root/'staged2'
            subprocess.run([sys.executable, guard, str(source), str(staged_output2), '--prepare-only'], check=True, stdout=subprocess.DEVNULL)
            prepared2, = root.glob('.staged2.partial-*')
            saved_edges = (root/'stream'/'edges.tsv').read_bytes()
            (prepared2/'edges.tsv').write_bytes(saved_edges)
            checkpoint_path = prepared2/'checkpoint.json'
            checkpoint = json.loads(checkpoint_path.read_text())
            checkpoint['phase'] = 'edges'
            checkpoint['sha256']['edges.tsv'] = hashlib.sha256(saved_edges).hexdigest()
            checkpoint_path.write_text(json.dumps(checkpoint))
            result = subprocess.run([sys.executable, guard, str(source), str(staged_output2), '--resume-prepared', str(prepared2)], check=True, capture_output=True, text=True)
            self.assertIn('Reusing verified sorted edges', result.stdout)
            self.assertEqual((staged_output2/'graph.bin').read_bytes(), contents)
            staged_binary = root/'staged-binary'
            subprocess.run([sys.executable, guard, str(source), str(staged_binary), '--prepare-only', '--binary-edges'], check=True, stdout=subprocess.DEVNULL)
            prepared_binary, = root.glob('.staged-binary.partial-*')
            binary_edges = struct.pack('<QQ', (1 << 32) | 2, (2 << 32) | 5)
            (prepared_binary/'edges.bin').write_bytes(binary_edges)
            checkpoint_path = prepared_binary/'checkpoint.json'
            checkpoint = json.loads(checkpoint_path.read_text())
            checkpoint['phase'] = 'binary_edges'
            checkpoint['sha256']['edges.bin'] = hashlib.sha256(binary_edges).hexdigest()
            checkpoint_path.write_text(json.dumps(checkpoint))
            wrong_format = subprocess.run([sys.executable, guard, str(source), str(staged_binary), '--resume-prepared', str(prepared_binary)], capture_output=True, text=True)
            self.assertNotEqual(wrong_format.returncode, 0)
            self.assertIn('edge format', wrong_format.stderr)
            result = subprocess.run([sys.executable, guard, str(source), str(staged_binary), '--resume-prepared', str(prepared_binary), '--binary-edges'], check=True, capture_output=True, text=True)
            self.assertIn('Reusing verified sorted edges', result.stdout)
            self.assertEqual((staged_binary/'graph.bin').read_bytes(), contents)
            stopped_output = root / 'stopped'
            stopped = subprocess.run([sys.executable, str(ROOT / 'scripts/build_wikipedia_graph.py'), str(source), str(stopped_output), '--min-free-gib', '1000000000'], capture_output=True, text=True)
            self.assertNotEqual(stopped.returncode, 0)
            self.assertIn('disk reserve', stopped.stderr)
            self.assertFalse(stopped_output.exists())
            (source/'dump_manifest.json').write_text(json.dumps({'format': 'sdow-dump-v1', 'sha1': {}}))
            mismatch = subprocess.run([sys.executable, str(ROOT / 'scripts/assemble_wikipedia_graph.py'), str(source), str(root/'mismatch')], capture_output=True, text=True)
            self.assertNotEqual(mismatch.returncode, 0)
            self.assertIn('checksum mismatch', mismatch.stderr)
            with gzip.open(source / 'pagelinks.sql.gz', 'wt') as f:
                f.write('CREATE TABLE `pagelinks` (\n  `pl_from` int,\n  `pl_from_namespace` int,\n  `pl_target_id` int\n) ENGINE=x;\nINSERT INTO `pagelinks` VALUES\n(1,0,11),(broken);\n')
            failed = subprocess.run([sys.executable, '-m', 'sdow.wikipedia_dump', 'fast', str(source), str(root / 'invalid')], cwd=ROOT, capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn('Unrecognized pagelinks row', failed.stderr)


if __name__ == '__main__': unittest.main()
