import concurrent.futures
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path

from sdow.database import Database, _connect_searches_database


class HistoryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.history = Path(directory.name) / 'searches.sqlite'
        schema = Path(__file__).resolve().parents[1] / 'sql' / 'createSearchesTable.sql'
        with closing(sqlite3.connect(self.history)) as conn:
            conn.executescript(schema.read_text())

        self.db = Database.__new__(Database)
        self.db._history_lock = threading.RLock()
        self.db.searches_conn = _connect_searches_database(self.history)
        self.addCleanup(self.db.searches_conn.close)

    def write_search(self, source_id):
        target_id = source_id + 1
        self.db.insert_result({
            'source_id': source_id,
            'target_id': target_id,
            'duration': 0.1,
            'paths': [[source_id, target_id]],
        })

    def test_concurrent_history_is_durable_for_accepted_writes(self):
        def try_write(source_id):
            try:
                self.write_search(source_id)
            except sqlite3.OperationalError as error:
                if str(error) != 'search history writer is busy':
                    raise
                return None
            return source_id

        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as workers:
            accepted = [source_id for source_id in workers.map(try_write, range(1, 251))
                        if source_id is not None]

        self.assertTrue(accepted)
        with closing(sqlite3.connect(self.history)) as reader:
            rows = reader.execute('SELECT source_id FROM searches ORDER BY source_id').fetchall()
        self.assertEqual(rows, [(source_id,) for source_id in accepted])

    def test_locked_commit_fails_promptly_and_rolls_back(self):
        statements = []
        self.db.searches_conn.set_trace_callback(statements.append)
        with closing(sqlite3.connect(self.history)) as reader:
            # A reader allows INSERT but blocks the exclusive lock needed by COMMIT.
            reader.execute('BEGIN')
            reader.execute('SELECT COUNT(*) FROM searches').fetchone()
            started = time.monotonic()
            with self.assertRaisesRegex(sqlite3.OperationalError, 'database is locked'):
                self.write_search(source_id=1)
            self.assertLess(time.monotonic() - started, 0.5)
            self.assertEqual(statements[-2:], ['COMMIT', 'ROLLBACK'])
            self.assertFalse(self.db.searches_conn.in_transaction)
            reader.rollback()

            self.write_search(source_id=3)
            self.assertEqual(reader.execute('SELECT source_id FROM searches').fetchall(), [(3,)])

    def test_history_writer_does_not_wait_behind_another_thread(self):
        # Keep the lock held until the other thread attempts its write.
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as worker:
            with self.db._history_lock:
                write = worker.submit(self.write_search, 1)
                with self.assertRaisesRegex(sqlite3.OperationalError, 'writer is busy'):
                    write.result(timeout=1)
        self.write_search(source_id=3)
        with closing(sqlite3.connect(self.history)) as reader:
            self.assertEqual(reader.execute('SELECT source_id FROM searches').fetchall(), [(3,)])
