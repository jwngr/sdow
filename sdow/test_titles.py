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
        self.db._title_cache = OrderedDict()
        self.db.sdow_conn = sqlite3.connect(':memory:')
        self.db.sdow_cursor = self.db.sdow_conn.cursor()
        self.db.sdow_cursor.execute('CREATE TABLE pages (id INTEGER PRIMARY KEY, title TEXT)')
        self.db.sdow_cursor.executemany('INSERT INTO pages VALUES (?, ?)', [(i, f'Page_{i}') for i in range(1, 1002)])
        self.db.wikipedia_base = 'https://en.wikipedia.org'

    def tearDown(self):
        self.db.sdow_conn.close()

    def test_immutable_title_cache_avoids_repeated_sql(self):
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

class CompactTitleTest(unittest.TestCase):
    def setUp(self):
        from sdow.title_hash import register_title_hash
        self.db = Database.__new__(Database)
        self.db._lock = threading.RLock()
        self.db._compact_pages = True
        self.db._has_unicode_title_keys = True
        self.db.sdow_conn = sqlite3.connect(':memory:')
        register_title_hash(self.db.sdow_conn)
        self.db.sdow_cursor = self.db.sdow_conn.cursor()
        self.db.sdow_conn.executescript("""
            CREATE TABLE pages(id INTEGER PRIMARY KEY, title TEXT, is_redirect INTEGER, target_id INTEGER);
            CREATE INDEX pages_title_hash_index ON pages(title_hash(title));
            CREATE TABLE unicode_title_keys(title_key TEXT, page_id INTEGER);
            INSERT INTO pages VALUES
              (0, 'Zero', 0, NULL), (1, 'Alpha', 0, NULL), (2, 'Alias', 1, 0),
              (3, 'Broken', 1, NULL), (4, 'Straße', 0, NULL),
              (5, '17647359093005199543', 0, NULL), (6, '18235172595354428644', 0, NULL);
            INSERT INTO unicode_title_keys VALUES ('strasse', 4);
        """)

    def tearDown(self):
        self.db.sdow_conn.close()

    def test_lookup_redirect_unicode_and_collisions(self):
        from sdow.title_hash import title_hash
        self.assertEqual(title_hash('17647359093005199543'), title_hash('18235172595354428644'))
        self.assertEqual(self.db.fetch_page('18235172595354428644')[0], 6)
        self.assertEqual(self.db.fetch_page('ALPHA'), (1, 'Alpha', False))
        self.assertEqual(self.db.fetch_page('Alias'), (0, 'Zero', True))
        self.assertEqual(self.db.fetch_page('STRASSE'), (4, 'Straße', False))
        with self.assertRaises(ValueError):
            self.db.fetch_page('Broken')
        plan = self.db.sdow_conn.execute('EXPLAIN QUERY PLAN SELECT id FROM pages WHERE title_hash(title)=title_hash(?) AND title=? COLLATE NOCASE', ('Alpha', 'Alpha')).fetchall()
        self.assertTrue(any('pages_title_hash_index' in row[3] for row in plan))


if __name__ == '__main__': unittest.main()
