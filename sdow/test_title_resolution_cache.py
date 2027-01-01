import sqlite3
import threading
import unittest
from collections import OrderedDict

from sdow.database import Database
from sdow.title_hash import register_title_hash


class TitleResolutionCacheTest(unittest.TestCase):
    def setUp(self):
        self.db = Database.__new__(Database)
        self.db._lock = threading.RLock()
        self.db._title_cache = OrderedDict()
        self.db._compact_pages = True
        self.db._has_unicode_title_keys = False
        self.db.sdow_conn = sqlite3.connect(':memory:')
        register_title_hash(self.db.sdow_conn)
        self.db.sdow_cursor = self.db.sdow_conn.cursor()
        self.db.sdow_conn.executescript("""
            CREATE TABLE pages(id INTEGER PRIMARY KEY, title TEXT, is_redirect INTEGER, target_id INTEGER);
            CREATE INDEX pages_title_hash_index ON pages(title_hash(title));
            INSERT INTO pages VALUES (4, 'Zero_Page', 0, NULL),
                                     (1, 'Alias', 1, 4),
                                     (2, '  Other_Title  ', 0, NULL),
                                     (3, 'Other_alias', 1, 2);
        """)
        self.addCleanup(self.db.sdow_conn.close)

    def test_resolution_seeds_result_titles_for_direct_and_redirect(self):
        self.assertEqual(self.db.fetch_page('zero page'), (4, 'Zero Page', False))
        self.assertEqual(self.db.fetch_page('Other alias'), (2, 'Other Title', True))
        executed = []
        self.db.sdow_conn.set_trace_callback(executed.append)
        self.assertEqual(self.db.fetch_page_titles([4, 2]), {4: 'Zero Page', 2: '  Other Title  '})
        self.assertFalse(executed)

    def test_redirect_reuses_canonical_id_and_eviction_is_bounded(self):
        self.db._title_cache.update((i, str(i)) for i in range(100, 32868))
        self.assertEqual(self.db.fetch_page('Alias'), (4, 'Zero Page', True))
        self.assertEqual(len(self.db._title_cache), 32768)
        self.assertNotIn(100, self.db._title_cache)
        self.assertEqual(self.db._title_cache[4], 'Zero Page')

    def test_invalid_title_does_not_seed_cache(self):
        with self.assertRaises(ValueError):
            self.db.fetch_page('absent')
        self.assertFalse(self.db._title_cache)


class LegacyTitleResolutionCacheTest(unittest.TestCase):
    def setUp(self):
        self.db = Database.__new__(Database)
        self.db._lock = threading.RLock()
        self.db._title_cache = OrderedDict()
        self.db._compact_pages = False
        self.db._has_unicode_title_keys = False
        self.db.sdow_conn = sqlite3.connect(':memory:')
        self.db.sdow_cursor = self.db.sdow_conn.cursor()
        self.db.sdow_conn.executescript("""
            CREATE TABLE pages(id INTEGER PRIMARY KEY, title TEXT, is_redirect INTEGER);
            CREATE TABLE redirects(source_id INTEGER, target_id INTEGER);
            INSERT INTO pages VALUES (1, 'Target_Page', 0), (2, 'Alias', 1),
                                     (3, 'Missing_target', 1);
            INSERT INTO redirects VALUES (2, 1);
        """)
        self.addCleanup(self.db.sdow_conn.close)

    def test_legacy_redirect_seeds_canonical_title(self):
        self.assertEqual(self.db.fetch_page('Alias'), (1, 'Target Page', True))
        statements = []
        self.db.sdow_conn.set_trace_callback(statements.append)
        self.assertEqual(self.db.fetch_page_titles([1]), {1: 'Target Page'})
        self.assertFalse(statements)
        with self.assertRaises(ValueError):
            self.db.fetch_page('Missing target')
        self.assertEqual(self.db._title_cache, {1: 'Target Page'})


if __name__ == '__main__':
    unittest.main()
