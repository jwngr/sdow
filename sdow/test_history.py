import concurrent.futures
import sqlite3
import subprocess
import sys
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

    def test_concurrent_history_records_each_request_exactly_once(self):
        # Include intentional repeats of the same pair.
        ids = list(range(1, 251)) + [1, 1, 3]
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as workers:
            list(workers.map(self.write_search, ids))
        with closing(sqlite3.connect(self.history)) as reader:
            rows = reader.execute('SELECT source_id FROM searches ORDER BY source_id').fetchall()
        self.assertEqual(rows, [(source_id,) for source_id in sorted(ids)])

    def test_health_probe_checks_writer_without_recording_a_search(self):
        self.db.check_history_writer()
        with closing(sqlite3.connect(self.history)) as other:
            other.execute('BEGIN IMMEDIATE')
            with self.assertRaises(sqlite3.OperationalError):
                self.db.check_history_writer()
            other.rollback()
        self.db.check_history_writer()
        self.assertFalse(self.db.searches_conn.in_transaction)
        self.assertEqual(self.db.searches_conn.execute('SELECT COUNT(*) FROM searches').fetchone(), (0,))

    def test_probe_rejects_incompatible_history_table(self):
        self.db.searches_conn.execute('DROP TABLE searches')
        self.db.searches_conn.execute('CREATE TABLE searches(source_id INTEGER, target_id INTEGER)')
        with self.assertRaises(sqlite3.OperationalError):
            self.db.check_history_writer()
        self.assertFalse(self.db.searches_conn.in_transaction)

    def test_ignored_insert_is_not_acknowledged(self):
        self.db.searches_conn.execute(
            'CREATE TRIGGER skip BEFORE INSERT ON searches BEGIN SELECT RAISE(IGNORE); END')
        with self.assertRaises(sqlite3.IntegrityError):
            self.write_search(1)
        self.assertFalse(self.db.searches_conn.in_transaction)
        self.assertEqual(self.db.searches_conn.execute('SELECT COUNT(*) FROM searches').fetchone(), (0,))

    def test_locked_commit_fails_promptly_and_rolls_back(self):
        # Rollback-journal mode remains possible when WAL setup finds a lock.
        self.db.searches_conn.execute('PRAGMA journal_mode=DELETE')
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

    def test_wal_full_sync_and_reader_do_not_block_commit(self):
        self.assertEqual(self.db.searches_conn.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
        self.assertEqual(self.db.searches_conn.execute('PRAGMA synchronous').fetchone()[0], 2)
        with closing(sqlite3.connect(self.history)) as reader:
            reader.execute('BEGIN')
            self.assertEqual(reader.execute('SELECT COUNT(*) FROM searches').fetchone(), (0,))
            self.write_search(1)
            self.assertEqual(reader.execute('SELECT COUNT(*) FROM searches').fetchone(), (0,))
            reader.rollback()
            self.assertEqual(reader.execute('SELECT COUNT(*) FROM searches').fetchone(), (1,))

    def test_wal_writer_contention_fails_promptly_and_recovers(self):
        with closing(sqlite3.connect(self.history)) as other:
            other.execute('BEGIN IMMEDIATE')
            with self.assertRaisesRegex(sqlite3.OperationalError, 'database is locked'):
                self.write_search(1)
            self.assertFalse(self.db.searches_conn.in_transaction)
            other.rollback()
        self.write_search(3)
        self.assertEqual(self.db.searches_conn.execute('SELECT source_id FROM searches').fetchall(), [(3,)])

    def test_busy_wal_setup_keeps_startup_bounded_and_can_write_later(self):
        # Mode conversion needs an exclusive lock, unlike opening the database.
        self.db.searches_conn.execute('PRAGMA journal_mode=DELETE')
        with closing(sqlite3.connect(self.history)) as reader:
            reader.execute('BEGIN')
            reader.execute('SELECT COUNT(*) FROM searches').fetchone()
            started = time.monotonic()
            with self.assertLogs(level='WARNING') as logs:
                other = _connect_searches_database(self.history)
            with closing(other):
                self.assertLess(time.monotonic() - started, 0.5)
                self.assertEqual(other.execute('PRAGMA journal_mode').fetchone()[0], 'delete')
                self.assertEqual(other.execute('PRAGMA synchronous').fetchone()[0], 2)
                self.assertEqual(logs.records[-1].msg, {'event': 'history_wal_setup_busy'})
                reader.rollback()
                other.execute('INSERT INTO searches (source_id,target_id,duration,paths_count) VALUES (1,2,0,0)')
                other.commit()
                self.assertEqual(other.execute('SELECT COUNT(*) FROM searches').fetchone(), (1,))

    def test_committed_wal_recovers_after_abrupt_process_exit(self):
        self.db.searches_conn.close()
        script = '''import os, sqlite3, sys
from sdow.database import _connect_searches_database
c = _connect_searches_database(sys.argv[1])
c.execute('PRAGMA wal_autocheckpoint=0')
c.execute('INSERT INTO searches (source_id,target_id,duration,paths_count) VALUES (1,2,0,0)')
c.commit()
os._exit(0)
'''
        subprocess.run([sys.executable, '-c', script, str(self.history)], check=True, timeout=10)
        self.assertTrue(Path(str(self.history) + '-wal').exists())
        with closing(sqlite3.connect(self.history)) as reader:
            self.assertEqual(reader.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            self.assertEqual(reader.execute('SELECT source_id FROM searches').fetchall(), [(1,)])

    def test_wal_sidecars_are_no_more_permissive_than_database(self):
        path = self.history.parent / 'private.sqlite'
        with closing(sqlite3.connect(path)) as setup:
            setup.execute('CREATE TABLE data (value INTEGER)')
        path.chmod(0o600)
        with closing(_connect_searches_database(path)) as conn:
            conn.execute('INSERT INTO data VALUES (1)')
            conn.commit()
            for suffix in ('-wal', '-shm'):
                sidecar = Path(str(path) + suffix)
                self.assertTrue(sidecar.exists())
                self.assertEqual(sidecar.stat().st_mode & 0o077, 0)

    def test_history_writer_waits_for_a_brief_lock(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as worker:
            with self.db._history_lock:
                write = worker.submit(self.write_search, 1)
                with self.assertRaises(concurrent.futures.TimeoutError):
                    write.result(timeout=0.03)
            write.result(timeout=2)
        with closing(sqlite3.connect(self.history)) as reader:
            self.assertEqual(reader.execute('SELECT source_id FROM searches').fetchall(), [(1,)])
