import hashlib
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path

import generate_wikipedia_facts as facts


class FactsTest(unittest.TestCase):
    def test_counts_and_graph_metadata_are_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Two linked articles, one isolated article, and one redirect.
            block = struct.pack('<6Q2I', 0, 0, 1, 2, 2, 2, 2, 1)
            graph = struct.pack('<II', 5, 2) + block + block
            (root / 'graph.bin').write_bytes(graph)
            with sqlite3.connect(root / 'metadata.sqlite') as db:
                db.executescript('''
                    CREATE TABLE pages(id INTEGER PRIMARY KEY, title TEXT, is_redirect INTEGER);
                    INSERT INTO pages VALUES (1,'Alpha',0),(2,'Beta',0),(3,'C!',0),(4,'Redirect',1);
                    CREATE TABLE redirects(source_id INTEGER, target_id INTEGER);
                    INSERT INTO redirects VALUES (4,1);
                    CREATE TABLE packed_graph_info(nodes INTEGER, edges INTEGER, sha256 TEXT);
                ''')
                db.execute('INSERT INTO packed_graph_info VALUES (5, 2, ?)', (hashlib.sha256(graph).hexdigest(),))
            result = facts.generate(root)
            self.assertIn('Wikipedia contains 3 pages.', result)
            self.assertIn('There are a total of 2 links between Wikipedia pages.', result)
            self.assertIn('1 Wikipedia pages (33.333%) have no incoming or outgoing links.', result)
            self.assertIn('"Alpha" has 1 outgoing links.', result)
            with sqlite3.connect(root / 'metadata.sqlite') as db:
                from sdow.title_hash import register_title_hash
                register_title_hash(db)
                db.executescript("""
                    DROP TABLE redirects;
                    ALTER TABLE pages RENAME TO old_pages;
                    CREATE TABLE pages(id INTEGER PRIMARY KEY, title TEXT, target_id INTEGER);
                    INSERT INTO pages SELECT id, title, CASE WHEN is_redirect=1 THEN 1 ELSE NULL END FROM old_pages;
                    DROP TABLE old_pages;
                    INSERT INTO pages VALUES (5, 'Unresolved', -1);
                    CREATE INDEX pages_title_hash_index ON pages(title_hash(title));
                """)
            self.assertEqual(facts.generate(root), result)
            with sqlite3.connect(root / 'metadata.sqlite') as db:
                db.execute("UPDATE packed_graph_info SET sha256='wrong'")
            with self.assertRaisesRegex(ValueError, 'do not match'):
                facts.generate(root)


if __name__ == '__main__':
    unittest.main()
