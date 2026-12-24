import sqlite3
from collections import OrderedDict
import threading
import unittest

from sdow.database import Database
from sdow.helpers import local_pages_info


class BatchTitleTest(unittest.TestCase):
    def setUp(self):
        self.db = Database.__new__(Database)
        self.db._lock = threading.RLock()
        self.db.graph = object()
        self.db._title_cache = OrderedDict()
        self.db.sdow_conn = sqlite3.connect(':memory:')
        self.db.sdow_cursor = self.db.sdow_conn.cursor()
        self.db.sdow_cursor.execute('CREATE TABLE pages (id INTEGER PRIMARY KEY, title TEXT)')
        self.db.sdow_cursor.executemany('INSERT INTO pages VALUES (?, ?)', [(i, f'Page_{i}') for i in range(1, 1002)])
        self.db.wikipedia_base = 'https://en.wikipedia.org'

    def tearDown(self):
        self.db.sdow_conn.close()

    def test_immutable_title_cache_avoids_repeated_sql(self):
        self.db.graph = object()
        self.db._title_cache = OrderedDict()
        statements=[]
        self.db.sdow_conn.set_trace_callback(statements.append)
        self.assertEqual(self.db.fetch_page_titles([1,2]),{1:'Page 1',2:'Page 2'})
        self.assertEqual(self.db.fetch_page_titles([2,1]),{2:'Page 2',1:'Page 1'})
        self.assertEqual(sum(statement.startswith('SELECT') for statement in statements),1)

    def test_batch_and_missing(self):
        self.assertEqual(len(self.db.fetch_page_titles(range(1,1002))), 1001)
        self.assertEqual(self.db.fetch_page_titles([1,1,2]), {1:'Page 1',2:'Page 2'})
        with self.assertRaises(ValueError): self.db.fetch_page_titles([1,1002])
        self.assertEqual(local_pages_info(['1','2'], self.db)[1]['title'], 'Page 1')

if __name__ == '__main__': unittest.main()
