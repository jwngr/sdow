import base64
import gzip
import hashlib
import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path

SPEC=importlib.util.spec_from_file_location('sdow_backup',Path(__file__).resolve().with_name('backup_history.py'))
MODULE=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(MODULE)

class Reply:
    def __init__(self,body,error=False,status_code=200):self.body=body;self.error=error;self.status_code=status_code
    def raise_for_status(self):
        if self.error:raise RuntimeError('simulated network failure')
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
            self.assertRegex(result['object'], r'^backups/\d{8}/searches\.sql\.gz$')
            restored=sqlite3.connect(':memory:');restored.executescript(gzip.decompress(fake.payload).decode())
            self.assertEqual(restored.execute('SELECT value FROM searches').fetchall(),[('keep',)])
            self.assertEqual(conn.execute('SELECT value FROM searches').fetchall(),[('keep',)])
            self.assertEqual(list((root/'work').iterdir()),[])
            conn.close();restored.close()
    def test_second_backup_same_day_gets_unique_name_without_overwrite(self):
        class CollisionCloud(FakeCloud):
            def __init__(self):
                super().__init__(); self.attempts = []
            def post(self, url, params, data, headers, timeout):
                self.attempts.append((params.copy(), data.read()))
                if len(self.attempts) == 1:
                    return Reply({}, status_code=412)
                data.seek(0)
                return super().post(url, params, data, headers, timeout)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); db=root/'history.sqlite'
            with sqlite3.connect(db) as c: c.execute('CREATE TABLE searches (value INTEGER)')
            fake=CollisionCloud(); result=MODULE.backup(db,root/'work','b','','private',fake)
            self.assertRegex(fake.attempts[0][0]['name'], r'^backups/\d{8}/searches\.sql\.gz$')
            self.assertRegex(result['object'], r'^backups/\d{8}/searches-\d{6}-[0-9a-f]{32}\.sql\.gz$')
            self.assertEqual(fake.attempts[0][1], fake.attempts[1][1])
            self.assertEqual([a[0]['ifGenerationMatch'] for a in fake.attempts], ['0', '0'])
            self.assertEqual([a[0]['predefinedAcl'] for a in fake.attempts], ['private', 'private'])

    def test_upload_failure_leaves_source_and_cleans_scratch(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);db=root/'history.sqlite'
            with sqlite3.connect(db) as c:c.execute('CREATE TABLE searches (value INTEGER)')
            with self.assertRaises(RuntimeError):MODULE.backup(db,root/'work','b','','uniform',FakeCloud(True))
            with sqlite3.connect(db) as c:self.assertEqual(c.execute('SELECT count(*) FROM searches').fetchone()[0],0)
            self.assertEqual(list((root/'work').iterdir()),[])

if __name__=='__main__':unittest.main()
