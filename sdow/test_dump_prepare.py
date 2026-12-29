"""Differential fixtures for the optional Rust SQL dump preparer."""
import gzip
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from sdow import dump_prepare, wikipedia_dump


def write_dump(directory, name, columns, rows):
    sql = [f'CREATE TABLE `{name}` (\n']
    sql.extend(f'  `{column}` int,\n' for column in columns[:-1])
    sql.append(f'  `{columns[-1]}` int\n) ENGINE=InnoDB;\n')
    sql.append(f'INSERT INTO `{name}` VALUES\n')
    sql.append(',\n'.join('(' + ','.join(row) + ')' for row in rows) + ';\n')
    with gzip.open(directory / f'{name}.sql.gz', 'wb') as out:
        out.write(''.join(sql).encode())


def write_empty_dump(directory, name, columns):
    sql = [f'CREATE TABLE `{name}` (\n']
    sql.extend(f'  `{column}` int,\n' for column in columns[:-1])
    sql.append(f'  `{columns[-1]}` int\n) ENGINE=InnoDB;\n')
    with gzip.open(directory / f'{name}.sql.gz', 'wb') as out:
        out.write(''.join(sql).encode())


def rows(db, table):
    return db.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()


class RustDumpPrepareTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('rustc') and shutil.which('gzip'), 'rustc and gzip are required')
    def test_matches_python_for_titles_redirects_and_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dumps = root / 'dumps'; dumps.mkdir()
            # Includes escaped SQL punctuation/bytes, namespace filtering, a
            # long redirect chain, a cycle, an external chain, and missing targets.
            write_dump(dumps, 'page', ['page_id', 'page_namespace', 'page_title', 'page_is_redirect'], [
                ('1','0',"'Alpha'",'0'), ('2','0',"'Beta'",'1'), ('3','0',"'Gamma'",'1'),
                ('4','0',"'Delta'",'1'), ('5','0',"'LoopA'",'1'), ('6','0',"'LoopB'",'1'),
                ('7','0',"'Outer'",'1'), ('8','0',"'Ext'",'1'), ('9','0',r"'Comma, (x) \'quote\' and \nline'",'0'),
                ('10','1',"'Ignored'",'0'),
                *[(str(i),'0',f"'Chain{i}'",'1') for i in range(11, 114)],
                ('114','-1',"'NegativeNamespace'",'0'),
            ])
            redirects = [
                ('2','0',"'Gamma'",'NULL'), ('3','0',"'Alpha'",'NULL'), ('4','0',"'Missing'",'NULL'),
                ('5','0',"'LoopB'",'NULL'), ('6','0',"'LoopA'",'NULL'), ('7','0',"'Ext'",'NULL'),
                ('8','0',"'Remote'", "'w'"),
                *[(str(i),'0',f"'Chain{i + 1}'",'NULL') for i in range(11, 113)],
                ('113','0',"'Alpha'",'NULL'),
                ('114','-1',"'Alpha'",'NULL'),
            ]
            write_dump(dumps, 'redirect', ['rd_from', 'rd_namespace', 'rd_title', 'rd_interwiki'], redirects)
            write_dump(dumps, 'linktarget', ['lt_id', 'lt_namespace', 'lt_title'], [
                ('1','0',"'Alpha'"), ('2','0',"'Ext'"), ('3','0',"'Missing'"), ('4','1',"'Alpha'"),
                ('5','0',r"'Comma, (x) \'quote\' and \nline'"),
                ('6','-1',"'Alpha'"),
                ('4294967296','0',"'Alpha'"), ('4294967297','0',"'Missing'"),
            ])
            python_work = root / 'python'; rust_work = root / 'rust'
            python_work.mkdir(); rust_work.mkdir()
            # `stream` creates the same tables itself; use the public preparation
            # path for a behavior baseline and request no pagelinks stage.
            wikipedia_dump.stream(dumps, python_work, prepare_only=True)
            dump_prepare.prepare(dumps, rust_work)
            py = sqlite3.connect(python_work / 'stage.sqlite')
            rs = sqlite3.connect(rust_work / 'stage.sqlite')
            for table in ('pages', 'target', 'direct', 'redirects', 'excluded_redirects'):
                self.assertEqual(rows(py, table), rows(rs, table), table)
            self.assertEqual((python_work / 'redirects.tsv').read_bytes(), (rust_work / 'redirects.tsv').read_bytes())
            self.assertIn((2, 1), rows(rs, 'redirects'))
            self.assertIn((3, 1), rows(rs, 'redirects'))
            self.assertIn((7,), rows(rs, 'excluded_redirects'))
            self.assertIn((8,), rows(rs, 'excluded_redirects'))
            self.assertNotIn((11, 1), rows(rs, 'redirects'))
            self.assertIn((13, 1), rows(rs, 'redirects'))
            self.assertIn((9, b"Comma, (x) 'quote' and \nline", 0), rows(rs, 'pages'))
            py.close(); rs.close()

    @unittest.skipUnless(shutil.which('rustc') and shutil.which('gzip'), 'rustc and gzip are required')
    def test_matches_python_when_redirect_and_linktarget_tables_are_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);dumps=root/'dumps';dumps.mkdir();python_work=root/'python';rust_work=root/'rust'
            python_work.mkdir()
            write_dump(dumps,'page',['page_id','page_namespace','page_title','page_is_redirect'],[('1','0',"'A'",'0')])
            write_empty_dump(dumps,'redirect',['rd_from','rd_namespace','rd_title','rd_interwiki'])
            write_empty_dump(dumps,'linktarget',['lt_id','lt_namespace','lt_title'])
            wikipedia_dump.stream(dumps,python_work,prepare_only=True)
            dump_prepare.prepare(dumps,rust_work)
            py=sqlite3.connect(python_work/'stage.sqlite');rs=sqlite3.connect(rust_work/'stage.sqlite')
            for table in ('pages','target','direct','redirects','excluded_redirects'):
                self.assertEqual(rows(py,table),rows(rs,table),table)
            self.assertEqual((python_work/'redirects.tsv').read_bytes(),(rust_work/'redirects.tsv').read_bytes())
            py.close();rs.close()

    @unittest.skipUnless(shutil.which('rustc') and shutil.which('gzip'), 'rustc and gzip are required')
    def test_rejects_unknown_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); dumps = root / 'dumps'; dumps.mkdir(); work=root/'work'
            write_dump(dumps, 'page', ['page_id', 'wrong_namespace', 'page_title', 'page_is_redirect'], [('1','0',"'A'",'0')])
            result = subprocess.run([str(dump_prepare.executable(root)), str(dumps), str(work)], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('unexpected page schema', result.stderr)

    @unittest.skipUnless(shutil.which('rustc') and shutil.which('gzip'), 'rustc and gzip are required')
    def test_rejects_empty_or_wrong_table_dump(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); dumps = root / 'dumps'; dumps.mkdir()
            write_dump(dumps, 'page', ['page_id', 'page_namespace', 'page_title', 'page_is_redirect'], [('1','0',"'A'",'0')])
            write_empty_dump(dumps, 'linktarget', ['lt_id', 'lt_namespace', 'lt_title'])
            binary = dump_prepare.executable(root)
            for name, content, expected in (
                ('empty', b'', 'missing redirect schema'),
                ('wrong-columns', b'CREATE TABLE `redirect` (\n `wrong` int\n);\n', 'unexpected redirect schema'),
                ('wrong-table', b'CREATE TABLE `other` (\n `rd_from` int,\n `rd_namespace` int,\n `rd_title` int,\n `rd_interwiki` int\n);\n', 'unexpected table'),
            ):
                with gzip.open(dumps / 'redirect.sql.gz', 'wb') as out:
                    out.write(content)
                result = subprocess.run([str(binary), str(dumps), str(root / name)], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0, name)
                self.assertIn(expected, result.stderr, name)

    @unittest.skipUnless(shutil.which('rustc') and shutil.which('gzip'), 'rustc and gzip are required')
    def test_rejects_oversized_sql_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); dumps = root / 'dumps'; dumps.mkdir()
            with gzip.open(dumps / 'page.sql.gz', 'wb') as out:
                out.write(b'x' * 65 + b'\n')
            binary = dump_prepare.executable(root)
            result = subprocess.run([str(binary), str(dumps), str(root / 'work')], capture_output=True, text=True,
                                    env={**os.environ, 'SDOW_DUMP_MAX_LINE_BYTES': '64'})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('SQL line exceeds SDOW_DUMP_MAX_LINE_BYTES (64)', result.stderr)

    @unittest.skipUnless(shutil.which('rustc') and shutil.which('gzip'), 'rustc and gzip are required')
    def test_rejects_negative_mapped_target_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); dumps = root / 'dumps'; dumps.mkdir()
            write_dump(dumps, 'page', ['page_id', 'page_namespace', 'page_title', 'page_is_redirect'], [('1', '0', "'A'", '0')])
            write_empty_dump(dumps, 'redirect', ['rd_from', 'rd_namespace', 'rd_title', 'rd_interwiki'])
            write_dump(dumps, 'linktarget', ['lt_id', 'lt_namespace', 'lt_title'], [('-1', '0', "'A'")])
            result = subprocess.run([str(dump_prepare.executable(root)), str(dumps), str(root / 'work')], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('invalid lt_id: -1', result.stderr)
            self.assertFalse((root / 'work' / 'stage.sqlite').exists())

    @unittest.skipUnless(shutil.which('rustc') and shutil.which('gzip'), 'rustc and gzip are required')
    def test_rejects_insert_with_explicit_column_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); dumps = root / 'dumps'; dumps.mkdir()
            write_dump(dumps, 'page', ['page_id', 'page_namespace', 'page_title', 'page_is_redirect'], [('1', '0', "'A'", '0')])
            write_empty_dump(dumps, 'redirect', ['rd_from', 'rd_namespace', 'rd_title', 'rd_interwiki'])
            write_empty_dump(dumps, 'linktarget', ['lt_id', 'lt_namespace', 'lt_title'])
            with gzip.open(dumps / 'linktarget.sql.gz', 'ab') as out:
                out.write(b"INSERT INTO `linktarget` (`lt_namespace`,`lt_id`,`lt_title`) VALUES (0,123,'A');\n")
            result = subprocess.run([str(dump_prepare.executable(root)), str(dumps), str(root / 'work')], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('unsupported linktarget INSERT: expected VALUES', result.stderr)
            self.assertFalse((root / 'work' / 'stage.sqlite').exists())

    @unittest.skipUnless(shutil.which('rustc') and shutil.which('gzip'), 'rustc and gzip are required')
    def test_rejects_malformed_insert_tuple(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); dumps = root / 'dumps'; dumps.mkdir(); work=root/'work'
            write_dump(dumps, 'page', ['page_id', 'page_namespace', 'page_title', 'page_is_redirect'], [('1','0',"'A'",'0')])
            with gzip.open(dumps / 'page.sql.gz', 'ab') as out:
                out.write(b"INSERT INTO `page` VALUES (2,0,'unterminated,0);\n")
            result = subprocess.run([str(dump_prepare.executable(root)), str(dumps), str(work)], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertRegex(result.stderr, r'unterminated quoted SQL field|malformed page INSERT|tuple spans lines')

    @unittest.skipUnless(shutil.which('rustc') and shutil.which('gzip'), 'rustc and gzip are required')
    def test_rejects_truncated_gzip_and_prevents_partial_output_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); dumps = root / 'dumps'; dumps.mkdir(); work=root/'work'
            write_dump(dumps, 'page', ['page_id', 'page_namespace', 'page_title', 'page_is_redirect'], [('1','0',"'A'",'0')])
            write_dump(dumps, 'redirect', ['rd_from', 'rd_namespace', 'rd_title', 'rd_interwiki'], [('1','0',"'A'",'NULL')])
            write_dump(dumps, 'linktarget', ['lt_id', 'lt_namespace', 'lt_title'], [('1','0',"'A'")])
            path=dumps/'linktarget.sql.gz'; path.write_bytes(path.read_bytes()[:-5])
            binary=dump_prepare.executable(root)
            failed=subprocess.run([str(binary),str(dumps),str(work)],capture_output=True,text=True)
            self.assertNotEqual(failed.returncode,0)
            self.assertIn('gzip failed',failed.stderr)
            self.assertFalse((work/'stage.sqlite').exists())
            self.assertTrue((work/'stage.sqlite.partial').exists())
            self.assertTrue((work/'redirects.tsv.partial').exists())
            self.assertFalse((work/'redirects.tsv').exists())
            retry=subprocess.run([str(binary),str(dumps),str(work)],capture_output=True,text=True)
            self.assertNotEqual(retry.returncode,0)
            self.assertIn('outputs already exist',retry.stderr)

    @unittest.skipUnless(shutil.which('rustc') and shutil.which('gzip'), 'rustc and gzip are required')
    def test_page_id_limit_has_actionable_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);dumps=root/'dumps';dumps.mkdir();work=root/'work'
            write_dump(dumps,'page',['page_id','page_namespace','page_title','page_is_redirect'],[('4','0',"'A'",'0')])
            write_empty_dump(dumps,'redirect',['rd_from','rd_namespace','rd_title','rd_interwiki'])
            write_empty_dump(dumps,'linktarget',['lt_id','lt_namespace','lt_title'])
            binary=dump_prepare.executable(root)
            result=subprocess.run([str(binary),str(dumps),str(work)],capture_output=True,text=True,
                                  env={**os.environ,'SDOW_DUMP_PREPARE_MAX_PAGE_ID':'3'})
            self.assertNotEqual(result.returncode,0)
            self.assertIn('page ID 4 exceeds SDOW_DUMP_PREPARE_MAX_PAGE_ID (3)',result.stderr)


if __name__ == '__main__':
    unittest.main()
