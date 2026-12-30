"""Regression tests for packed graph build and startup edge cases."""
import contextlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sdow.database import Database


class BuildHardeningTest(unittest.TestCase):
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
