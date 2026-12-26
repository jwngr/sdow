import base64
import datetime
import gzip
import hashlib
import importlib.util
import sqlite3
import tempfile
import unittest
from unittest import mock
from pathlib import Path

SPEC=importlib.util.spec_from_file_location('sdow_backup',Path(__file__).resolve().with_name('backup_history.py'))
MODULE=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(MODULE)

class Reply:
    def __init__(self,body,error=False,status_code=200):self.body=body;self.error=error;self.status_code=status_code
    def raise_for_status(self):
        if self.error or self.status_code >= 400:raise RuntimeError('simulated network failure')
    def json(self):return self.body

class FakeCloud:
    def __init__(self,fail=False):self.fail=fail;self.params=None;self.payload=None
    def get(self,url,**kwargs):return Reply({'access_token':'test-token'})
    def post(self,url,params,data,headers,timeout):
        self.params=params;self.payload=data.read()
        assert int(headers['Content-Length'])==len(self.payload)
        digest=base64.b64encode(hashlib.md5(self.payload).digest()).decode()
        return Reply({'size':str(len(self.payload)),'md5Hash':digest,'generation':'1'},self.fail)

class BackupTest(unittest.TestCase):
    def test_snapshot_includes_committed_wal_and_stays_private(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);db=root/'history.sqlite';conn=sqlite3.connect(db)
            conn.execute('PRAGMA journal_mode=WAL');conn.execute('CREATE TABLE searches (value TEXT)')
            conn.execute("INSERT INTO searches VALUES ('keep')");conn.commit()
            fake=FakeCloud();result=MODULE.backup(db,root/'work','private-bucket','billing-project','private',fake)
            self.assertEqual(fake.params['predefinedAcl'],'private')
            self.assertEqual(fake.params['ifGenerationMatch'],'0')
            self.assertRegex(result['object'], r'^backups/\d{8}-\d{4}/searches\.sql\.gz$')
            restored=sqlite3.connect(':memory:');restored.executescript(gzip.decompress(fake.payload).decode())
            self.assertEqual(restored.execute('SELECT value FROM searches').fetchall(),[('keep',)])
            self.assertEqual(conn.execute('SELECT value FROM searches').fetchall(),[('keep',)])
            self.assertEqual(list((root/'work').iterdir()),[])
            conn.close();restored.close()
    def test_backups_on_same_day_use_utc_minute_names(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); db=root/'history.sqlite'
            with sqlite3.connect(db) as c: c.execute('CREATE TABLE searches (value INTEGER)')
            times=[datetime.datetime(2026,12,26,10,5,tzinfo=datetime.timezone.utc),
                   datetime.datetime(2026,12,26,10,6,tzinfo=datetime.timezone.utc)]
            with mock.patch.object(MODULE.datetime, 'datetime') as clock:
                clock.now.side_effect=times
                first=MODULE.backup(db,root/'work','b','','uniform',FakeCloud())
                second=MODULE.backup(db,root/'work','b','','uniform',FakeCloud())
            self.assertEqual(first['object'], 'backups/20261226-1005/searches.sql.gz')
            self.assertEqual(second['object'], 'backups/20261226-1006/searches.sql.gz')

    def test_backup_in_same_minute_fails_without_overwriting(self):
        class CollisionCloud(FakeCloud):
            def __init__(self, status):
                super().__init__(); self.attempts = []; self.status = status
            def post(self, url, params, data, headers, timeout):
                self.attempts.append((params.copy(), data.read()))
                return Reply({}, status_code=self.status)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); db=root/'history.sqlite'
            with sqlite3.connect(db) as c: c.execute('CREATE TABLE searches (value INTEGER)')
            for status, message in ((412, 'already exists for this UTC minute'), (403, 'simulated network failure')):
                with self.subTest(status=status):
                    fake=CollisionCloud(status)
                    with self.assertRaisesRegex(RuntimeError, message):
                        MODULE.backup(db,root/'work','b','','private',fake)
                    self.assertEqual(len(fake.attempts), 1)
                    self.assertRegex(fake.attempts[0][0]['name'], r'^backups/\d{8}-\d{4}/searches\.sql\.gz$')
                    self.assertEqual(fake.attempts[0][0]['ifGenerationMatch'], '0')
                    self.assertEqual(fake.attempts[0][0]['predefinedAcl'], 'private')
                    self.assertEqual(list((root/'work').iterdir()),[])

    def test_upload_failure_leaves_source_and_cleans_scratch(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);db=root/'history.sqlite'
            with sqlite3.connect(db) as c:c.execute('CREATE TABLE searches (value INTEGER)')
            with self.assertRaises(RuntimeError):MODULE.backup(db,root/'work','b','','uniform',FakeCloud(True))
            with sqlite3.connect(db) as c:self.assertEqual(c.execute('SELECT count(*) FROM searches').fetchone()[0],0)
            self.assertEqual(list((root/'work').iterdir()),[])

if __name__=='__main__':unittest.main()
