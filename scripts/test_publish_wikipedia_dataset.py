import contextlib
import hashlib
import json
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import publish_wikipedia_dataset as publisher


class PublishDatasetTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        graph = struct.pack('<II4Q', 1, 0, 0, 0, 0, 0)
        (self.root / 'graph.bin').write_bytes(graph)
        digest = hashlib.sha256(graph).hexdigest()
        (self.root / 'manifest.json').write_text(json.dumps({
            'source': {'wiki': 'enwiki', 'date': '20261201'},
            'graph_sha256': digest, 'nodes_in_id_range': 1, 'edges': 0,
        }))
        with contextlib.closing(sqlite3.connect(self.root / 'metadata.sqlite')) as db, db:
            db.executescript('''CREATE TABLE pages(id INTEGER, title TEXT, is_redirect INTEGER);
                CREATE TABLE redirects(source_id INTEGER, target_id INTEGER);
                CREATE TABLE packed_dataset_info(wiki TEXT);
                CREATE TABLE packed_graph_info(nodes INTEGER, edges INTEGER, sha256 TEXT);
                INSERT INTO packed_dataset_info VALUES ('enwiki');''')
            db.execute('INSERT INTO packed_graph_info VALUES (1, 0, ?)', (digest,))

    def test_uploads_only_dataset_files_with_checksum_marker_last(self):
        with mock.patch.object(publisher.subprocess, 'run') as run:
            dest = publisher.publish(self.root, 'example', 'billing')
        self.assertEqual(dest, 'gs://example/dumps/20261201/')
        calls = [call.args[0] for call in run.call_args_list]
        self.assertEqual([Path(call[-2]).name for call in calls],
                         ['graph.bin', 'metadata.sqlite', 'manifest.json', 'SHA256SUMS'])
        self.assertTrue(all('--if-generation-match=0' in call and '--predefined-acl=publicRead' in call for call in calls))

    def test_refuses_metadata_containing_history(self):
        with contextlib.closing(sqlite3.connect(self.root / 'metadata.sqlite')) as db, db:
            db.execute('CREATE TABLE searches(value TEXT)')
        with mock.patch.object(publisher.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'unexpected tables'):
                publisher.publish(self.root, 'example', 'billing')
        run.assert_not_called()

    def test_refuses_mismatched_graph_before_upload(self):
        with contextlib.closing(sqlite3.connect(self.root / 'metadata.sqlite')) as db, db:
            db.execute("UPDATE packed_graph_info SET sha256='wrong'")
        with mock.patch.object(publisher.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'do not match'):
                publisher.publish(self.root, 'example', 'billing')
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
