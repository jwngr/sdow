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

BUILD = Path(__file__).with_name('build.py')


class PipelineTest(unittest.TestCase):
    def test_binary_external_sort_multirun_and_truncation(self):
        import random
        sys.path.insert(0, str(BUILD.parents[2]))
        from sdow.edge_sort import executable, sort_process
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            executable(work)
            rng = random.Random(56)
            keys = [(rng.randrange(16) << 32) | rng.randrange(17) for _ in range(250)]
            data = b''.join(struct.pack('<Q', k) for k in keys)
            with mock.patch.dict(os.environ, {'SDOW_EDGE_SORT_CHUNK_KEYS':'5', 'SDOW_EDGE_SORT_FAN_IN':'3'}):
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
        sys.path.insert(0, str(BUILD.parents[2]))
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

    def test_remote_details_failure_falls_back_for_remaining_batches(self):
        sys.path.insert(0, str(BUILD.parents[2]))
        from sdow.helpers import fetch_wikipedia_pages_info
        import requests
        database = mock.Mock()
        database.fetch_page_titles.side_effect = lambda values: {value: f'Local {value}' for value in values}
        response = mock.Mock()
        response.json.return_value = {'query': {'pages': {str(i): {'title': f'Remote {i}', 'fullurl': f'https://example.org/{i}'} for i in range(1, 51)}}}
        with mock.patch.dict(os.environ, {'SDOW_OFFLINE': '0'}), mock.patch('sdow.helpers.requests.get', side_effect=[response, requests.Timeout('timeout')]):
            pages = fetch_wikipedia_pages_info([str(i) for i in range(1, 53)], database)
        self.assertEqual(len(pages), 52)
        self.assertEqual(pages[1]['title'], 'Remote 1')
        self.assertEqual(pages[52]['title'], 'Local 52')

    def test_packed_graph_rejects_truncation_and_bad_offsets(self):
        sys.path.insert(0, str(BUILD.parents[2]))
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
        from build import rows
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
            result = subprocess.run([sys.executable, str(BUILD), 'stream', str(source), str(Path(tmp) / 'out')], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Unexpected schema', result.stderr)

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

            # Run the exact redirect-trimming commands from the existing shell
            # pipeline, substituting gzip for pigz and capturing the output.
            original = (BUILD.parents[2] / 'scripts/buildDatabase.sh').read_text()
            start = original.index('  time pigz -dc $REDIRECTS_FILENAME')
            end = original.index('    | pigz --fast > redirects.txt.gz.tmp', start)
            pipeline = original[start:end].replace('  time pigz -dc $REDIRECTS_FILENAME', 'gzip -cd "$1"') + '    | cat\n'
            trimmed = subprocess.run(['bash', '-o', 'pipefail', '-c', pipeline, 'legacy-trim', str(source / 'redirect.sql.gz')], capture_output=True, text=True, check=True).stdout
            self.assertIn('3\tB', trimmed.splitlines())
            self.assertIn('4\tExternal', trimmed.splitlines())
            pages = root / 'legacy-pages.gz'
            redirects = root / 'legacy-redirects.gz'
            with gzip.open(pages, 'wt') as f:
                f.write('1\tA\t0\n2\tB\t0\n3\tExternal\t1\n4\tVia_external\t1\n5\tGood\t0\n6\tLocal\t1\n7\tNull_local\t1\n8\tEmpty_local\t1\n9\tDeep_external\t1\n10\tExternal_missing\t1\n')
            with gzip.open(redirects, 'wt') as f: f.write(trimmed)
            code = (BUILD.parents[2] / 'scripts/replace_titles_in_redirects_file.py').read_text()
            import re
            code = re.sub(r"io\.BufferedReader\(gzip\.open\(([^,]+), 'r'\)\)", r"gzip.open(\1, 'rt')", code).replace('.iteritems()', '.items()')
            adapted = root / 'legacy-resolve.py'
            adapted.write_text(code)
            old_resolved = subprocess.check_output([sys.executable, str(adapted), str(pages), str(redirects)], text=True).splitlines()
            self.assertIn('3\t2', old_resolved)
            self.assertIn('4\t2', old_resolved)
            self.assertIn('9\t2', old_resolved)

            # This mode reproduces the existing shell pipeline, which discards
            # rd_interwiki and treats the same-titled local B as the destination.
            subprocess.run([sys.executable, str(BUILD), 'legacy', str(source), str(root / 'legacy')], check=True)
            legacy_redirects = (root / 'legacy' / 'redirects.tsv').read_text().splitlines()
            self.assertIn('3\t2', legacy_redirects)
            self.assertIn('4\t2', legacy_redirects)
            self.assertIn('9\t2', legacy_redirects)
            self.assertIn('1\t2', (root / 'legacy' / 'edges.tsv').read_text().splitlines())

            for mode in ('stream', 'fast'):
                subprocess.run([sys.executable, str(BUILD), mode, str(source), str(root / mode)], check=True)
                self.assertEqual((root / mode / 'redirects.tsv').read_text(), '6\t5\n7\t5\n8\t5\n')
                self.assertEqual((root / mode / 'edges.tsv').read_text(), '1\t5\n2\t5\n')
            output = root / 'packed'
            guard = BUILD.parents[2] / 'scripts/guard_packed_build.py'
            subprocess.run([sys.executable, str(guard), str(source), str(output), '--binary-edges'], check=True)
            from sdow.database import Database
            from sdow.breadth_first_search import breadth_first_search
            database = Database(str(output / 'metadata.sqlite'), str(output / 'searches.sqlite'), str(output / 'graph.bin'))
            try:
                self.assertEqual(database.fetch_page('Local'), (5, 'Good', True))
                for title in ('External', 'Via external', 'Deep external', 'External missing', 'Chain 116'):
                    with self.subTest(title=title), self.assertRaises(ValueError):
                        database.fetch_page(title)
                self.assertEqual(breadth_first_search(1, 2, database.graph), [])
                self.assertEqual(breadth_first_search(1, 5, database.graph), [[1, 5]])
            finally:
                database.graph.close()
                database.sdow_conn.close()
                database.searches_conn.close()

    def test_redirect_schema_requires_interwiki_field(self):
        from sdow.dump_builder import rows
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
                    f.write(') ENGINE=InnoDB;\n')
                    f.write(f'INSERT INTO `{name}` VALUES\n{data};\n')
            for mode in ('legacy', 'stream', 'fast'):
                subprocess.run([sys.executable, str(BUILD), mode, str(source), str(root / mode)], check=True)
                self.assertEqual((root / mode / 'edges.tsv').read_text(), '1\t2\n2\t5\n')
                self.assertEqual((root / mode / 'redirects.tsv').read_text(), '3\t2\n4\t2\n')
            # Run the actual old lookup scripts with Python 3 I/O compatibility edits.
            originals = BUILD.parents[2] / 'scripts'
            def adapted(name):
                code = (originals / name).read_text()
                import re
                code = re.sub(r"io\.BufferedReader\(gzip\.open\(([^,]+), 'r'\)\)", r"gzip.open(\1, 'rt')", code)
                code = code.replace('.iteritems()', '.items()')
                file = root / name
                file.write_text(code)
                return file
            def gz(name, text):
                file = root / name
                with gzip.open(file, 'wt') as f: f.write(text)
                return file
            pages = gz('pages.gz', "1\tA\t0\n2\tB\t0\n3\tC\t1\n4\tD\t1\n5\tO'Brien\t0\n6\tE\t1\n7\tF\t1\n")
            redirects = gz('redirects.gz', '3\tD\n4\tB\n6\tF\n7\tE\n')
            links = gz('links.gz', "1\tC\n1\tB\n3\tO'Brien\n5\tO'Brien\n1\tMissing\n")
            redirect_output = subprocess.check_output([sys.executable, str(adapted('replace_titles_in_redirects_file.py')), str(pages), str(redirects)], text=True)
            self.assertEqual(sorted(redirect_output.splitlines()), ['3\t2', '4\t2'])
            resolved = gz('resolved.gz', redirect_output)
            edge_output = subprocess.check_output([sys.executable, str(adapted('replace_titles_and_redirects_in_links_file.py')), str(pages), str(resolved), str(links)], text=True)
            self.assertEqual(sorted(set(edge_output.splitlines())), ['1\t2', '2\t5'])
            subprocess.run([sys.executable, str(BUILD.with_name('pack.py')), str(root / 'stream')], check=True, stdout=subprocess.DEVNULL)
            data = (root / 'stream' / 'graph.bin').read_bytes()
            nodes, count = struct.unpack_from('<II', data)
            self.assertEqual((nodes, count), (8, 2))
            forward = struct.unpack_from('<9Q', data, 8)
            self.assertEqual(forward, (0, 0, 1, 2, 2, 2, 2, 2, 2))
            self.assertEqual(struct.unpack_from('<2I', data, 8 + 9 * 8), (2, 5))
            reverse = struct.unpack_from('<9Q', data, 8 + 9 * 8 + 2 * 4)
            self.assertEqual(reverse, (0, 0, 0, 1, 1, 1, 2, 2, 2))
            self.assertEqual(struct.unpack_from('<2I', data, 8 + 2 * 9 * 8 + 2 * 4), (1, 2))
            # The optional binary sorter and direct forward packer must publish
            # the exact same graph as the established text pipeline.
            binary_artifact = root / 'binary-artifact'
            subprocess.run([sys.executable, str(BUILD.parents[2] / 'scripts/guard_packed_build.py'), str(source), str(binary_artifact), '--binary-edges'], check=True, stdout=subprocess.DEVNULL)
            self.assertEqual((binary_artifact / 'graph.bin').read_bytes(), data)
            self.assertEqual(json.loads((binary_artifact / 'manifest.json').read_text())['sampled_edges_verified'], 2)
            # Exercise the published artifact through the backend's actual database API.
            artifact = root / 'artifact'
            subprocess.run([sys.executable, str(BUILD.parents[2] / 'scripts/guard_packed_build.py'), str(source), str(artifact)], check=True, stdout=subprocess.DEVNULL)
            self.assertTrue((artifact/'build_stats.json').is_file())
            self.assertGreater(json.loads((artifact/'manifest.json').read_text())['sampled_edges_verified'], 0)
            sys.path.insert(0, str(BUILD.parents[2]))
            from sdow.database import Database
            database = Database(str(artifact/'metadata.sqlite'), str(artifact/'searches.sqlite'), str(artifact/'graph.bin'))
            self.assertEqual(database.fetch_page('C'), (2, 'B', True))
            self.assertEqual(database.fetch_page_title(6), 'E')
            with self.assertRaises(ValueError): database.fetch_page('E')
            self.assertEqual(database.compute_shortest_paths(1, 5), [[1, 2, 5]])
            self.assertEqual(database.compute_shortest_paths(5, 1), [])
            self.assertEqual(database.compute_shortest_paths(1, 1), [[1]])
            try:
                import flask  # noqa: F401
                import flask_compress  # noqa: F401
                import google.cloud.logging  # noqa: F401
            except ImportError:
                pass
            else:
                with mock.patch.dict(os.environ, {'SDOW_DATABASE': str(artifact/'metadata.sqlite'), 'SDOW_SEARCHES_DATABASE': str(artifact/'searches.sqlite'), 'SDOW_GRAPH_PATH': str(artifact/'graph.bin')}):
                    from sdow import server
                    with mock.patch.object(server, 'fetch_wikipedia_pages_info', return_value={'1': {}, '2': {}, '5': {}}):
                        response = server.app.test_client().post('/paths', json={'source': 'A', 'target': "O'Brien"})
                        def request(_):
                            return server.app.test_client().post('/paths', json={'source': 'A', 'target': "O'Brien"})
                        with ThreadPoolExecutor(max_workers=4) as workers:
                            responses = list(workers.map(request, range(12)))
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json['paths'], [[1, 2, 5]])
                    self.assertEqual(server.app.test_client().post('/paths', json={'source': 'A'}).status_code, 400)
                    self.assertTrue(all(r.status_code == 200 and r.json['paths'] == [[1, 2, 5]] for r in responses))
                    with mock.patch.dict(os.environ, {'SDOW_OFFLINE': '1'}), mock.patch('requests.get', side_effect=AssertionError('network used')):
                        offline = server.app.test_client().post('/paths', json={'source': 'A', 'target': "O'Brien"})
                    self.assertEqual(offline.status_code, 200)
                    self.assertEqual(offline.json['paths'], [[1, 2, 5]])
                    self.assertEqual(offline.json['pages']['5']['title'], "O'Brien")
                    self.assertIn('%27', offline.json['pages']['5']['url'])
                    import requests
                    with mock.patch('requests.get', side_effect=requests.ConnectionError('offline')):
                        fallback = server.app.test_client().post('/paths', json={'source': 'A', 'target': "O'Brien"})
                    self.assertEqual(fallback.status_code, 200)
                    self.assertEqual(fallback.json['pages']['5']['title'], "O'Brien")
                    server.database.graph.close()
                    server.database.sdow_conn.close()
                    server.database.searches_conn.close()
                environment = os.environ.copy()
                for key in ('SDOW_DATABASE', 'SDOW_GRAPH_PATH', 'SDOW_SEARCHES_DATABASE', 'SDOW_VERIFY_GRAPH'):
                    environment.pop(key, None)
                environment.update(SDOW_DATA_DIR=str(artifact), SDOW_OFFLINE='1')
                command = "from sdow.server import app; r=app.test_client().post('/paths',json={'source':'A','target':\"O'Brien\"}); assert r.status_code==200 and r.json['paths']==[[1,2,5]]"
                subprocess.run([sys.executable, '-c', command], cwd=BUILD.parents[2], env=environment, check=True)
            database.graph.close()
            database.sdow_conn.close()
            database.searches_conn.close()
            graph_file = artifact/'graph.bin'
            contents = graph_file.read_bytes()
            graph_file.write_bytes(contents[:-1] + bytes([contents[-1] ^ 1]))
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
            guard = str(BUILD.parents[2] / 'scripts/guard_packed_build.py')
            subprocess.run([sys.executable, guard, str(source), str(staged_output), '--prepare-only'], check=True, stdout=subprocess.DEVNULL)
            self.assertFalse(staged_output.exists())
            prepared, = root.glob('.staged.partial-*')
            self.assertTrue((prepared/'checkpoint.json').is_file())
            checkpoint_path = prepared/'checkpoint.json'
            current_checkpoint = checkpoint_path.read_text()
            old_checkpoint = json.loads(current_checkpoint)
            old_checkpoint['format'] = 'sdow-prepared-v1'
            checkpoint_path.write_text(json.dumps(old_checkpoint))
            old = subprocess.run([sys.executable, str(BUILD.parents[2] / 'scripts/build_packed_database.py'), str(source), str(staged_output), '--resume-prepared', str(prepared)], capture_output=True, text=True)
            self.assertNotEqual(old.returncode, 0)
            self.assertIn('Prepared checkpoint does not match', old.stderr)
            checkpoint_path.write_text(current_checkpoint)
            with (prepared/'.build.lock').open('a+') as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = subprocess.run([sys.executable, str(BUILD.parents[2] / 'scripts/build_packed_database.py'), str(source), str(staged_output), '--resume-prepared', str(prepared)], capture_output=True, text=True)
                self.assertNotEqual(locked.returncode, 0)
                self.assertIn('already in use', locked.stderr)
            redirects_file = prepared/'redirects.tsv'
            original_redirects = redirects_file.read_bytes()
            redirects_file.write_bytes(original_redirects + b'bad')
            rejected = subprocess.run([sys.executable, str(BUILD.parents[2] / 'scripts/build_packed_database.py'), str(source), str(staged_output), '--resume-prepared', str(prepared)], capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn('checkpoint checksum mismatch', rejected.stderr)
            redirects_file.write_bytes(original_redirects)
            (prepared/'graph.bin').write_bytes(b'incomplete')
            subprocess.run([sys.executable, guard, str(source), str(staged_output), '--resume-prepared', str(prepared)], check=True, stdout=subprocess.DEVNULL)
            self.assertEqual((staged_output/'graph.bin').read_bytes(), contents)
            self.assertIn('prepare_seconds', json.loads((staged_output/'build_stats.json').read_text()))
            staged_db = Database(str(staged_output/'metadata.sqlite'), str(staged_output/'searches.sqlite'), str(staged_output/'graph.bin'))
            self.assertEqual(staged_db.wikipedia_base, 'https://test.wikipedia.org')
            staged_db.graph.close()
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
            stopped = subprocess.run([sys.executable, str(BUILD.parents[2] / 'scripts/guard_packed_build.py'), str(source), str(stopped_output), '--min-free-gib', '1000000000'], capture_output=True, text=True)
            self.assertNotEqual(stopped.returncode, 0)
            self.assertIn('disk reserve', stopped.stderr)
            self.assertFalse(stopped_output.exists())
            (source/'dump_manifest.json').write_text(json.dumps({'format': 'sdow-dump-v1', 'sha1': {}}))
            mismatch = subprocess.run([sys.executable, str(BUILD.parents[2] / 'scripts/build_packed_database.py'), str(source), str(root/'mismatch')], capture_output=True, text=True)
            self.assertNotEqual(mismatch.returncode, 0)
            self.assertIn('checksum mismatch', mismatch.stderr)
            with gzip.open(source / 'pagelinks.sql.gz', 'wt') as f:
                f.write('CREATE TABLE `pagelinks` (\n  `pl_from` int,\n  `pl_from_namespace` int,\n  `pl_target_id` int\n) ENGINE=x;\nINSERT INTO `pagelinks` VALUES\n(1,0,11),(broken);\n')
            failed = subprocess.run([sys.executable, str(BUILD), 'fast', str(source), str(root / 'invalid')], capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn('Unrecognized pagelinks row', failed.stderr)


if __name__ == '__main__': unittest.main()
