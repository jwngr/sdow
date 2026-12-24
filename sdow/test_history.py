import concurrent.futures
import sqlite3
import tempfile
import unittest
import threading
from pathlib import Path
from sdow.database import Database


class HistoryTest(unittest.TestCase):
    def test_concurrent_history_is_durable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); metadata=root/'metadata'; history=root/'history'
            sqlite3.connect(metadata).close()
            with sqlite3.connect(history) as conn:
                conn.execute('CREATE TABLE searches (source_id INTEGER, target_id INTEGER, duration REAL, degrees_count INTEGER, paths_count INTEGER, created_at TEXT)')
            db=Database.__new__(Database)
            db._history_lock = threading.RLock()
            db.sdow_conn = sqlite3.connect(metadata)
            db.searches_conn = sqlite3.connect(history, check_same_thread=False)
            try:
                def write(i):
                    db.insert_result({'source_id':i+1,'target_id':i+2,'duration':.1,'paths':[[i+1,i+2]]})
                with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
                    list(ex.map(write,range(250)))
                with sqlite3.connect(history) as conn:
                    self.assertEqual(conn.execute('SELECT COUNT(*),COUNT(DISTINCT source_id) FROM searches').fetchone(),(250,250))
            finally:
                db.sdow_conn.close();db.searches_conn.close()

if __name__ == '__main__': unittest.main()
