"""Regression tests for packed graph build and startup edge cases."""
import contextlib
import os
import resource
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from sdow.database import Database
from sdow.pack_graph import max_rss_bytes
from sdow.wikipedia_dump import stream_fast_links


class BuildHardeningTest(unittest.TestCase):
    def test_empty_input_tables_have_clear_errors(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.closing(sqlite3.connect(':memory:')) as conn:
            conn.execute('CREATE TABLE pages (id INTEGER)')
            conn.execute('CREATE TABLE target (id INTEGER)')
            with self.assertRaisesRegex(ValueError, 'no pages'):
                stream_fast_links(conn, Path(tmp), Path(tmp))
            conn.execute('INSERT INTO pages VALUES (1)')
            with self.assertRaisesRegex(ValueError, 'no link targets'):
                stream_fast_links(conn, Path(tmp), Path(tmp))

    def test_peak_rss_units_on_linux_and_macos(self):
        with mock.patch('sdow.pack_graph.resource.getrusage', return_value=SimpleNamespace(ru_maxrss=123)):
            with mock.patch('sdow.pack_graph.sys.platform', 'linux'):
                self.assertEqual(max_rss_bytes(resource.RUSAGE_SELF), 123 * 1024)
                self.assertEqual(max_rss_bytes(resource.RUSAGE_CHILDREN), 123 * 1024)
            with mock.patch('sdow.pack_graph.sys.platform', 'darwin'):
                self.assertEqual(max_rss_bytes(resource.RUSAGE_SELF), 123)
                self.assertEqual(max_rss_bytes(resource.RUSAGE_CHILDREN), 123)

    def test_graph_validation_mapping_closed_on_success_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata, history = root / 'metadata.sqlite', root / 'history.sqlite'
            with contextlib.closing(sqlite3.connect(metadata)) as conn:
                conn.execute('CREATE TABLE packed_graph_info (nodes INTEGER, edges INTEGER)')
                conn.execute('INSERT INTO packed_graph_info VALUES (3, 1)')
                conn.commit()
            sqlite3.connect(history).close()
            for scenario in ('success', 'mismatch', 'worker failure'):
                graph = mock.Mock(nodes=4 if scenario == 'mismatch' else 3, edges=1)
                with self.subTest(scenario=scenario), \
                     mock.patch('sdow.database.PackedGraph', return_value=graph), \
                     mock.patch('sdow.rust_search.RustSearch') as worker, \
                     mock.patch.dict(os.environ, {'SDOW_RUST_SEARCH_BINARY': 'worker', 'SDOW_VERIFY_GRAPH': '0'}):
                    if scenario == 'mismatch':
                        with self.assertRaisesRegex(ValueError, 'do not match'):
                            Database(str(metadata), str(history), 'graph.bin')
                        worker.assert_not_called()
                    elif scenario == 'worker failure':
                        worker.side_effect = RuntimeError('worker failed')
                        with self.assertRaisesRegex(RuntimeError, 'worker failed'):
                            Database(str(metadata), str(history), 'graph.bin')
                    else:
                        db = Database(str(metadata), str(history), 'graph.bin')
                        self.assertFalse(hasattr(db, 'graph'))
                        db.sdow_conn.close()
                        db.searches_conn.close()
                    graph.close.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
