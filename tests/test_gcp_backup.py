import base64
import gzip
import hashlib
import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path

SPEC=importlib.util.spec_from_file_location('sdow_backup',Path(__file__).resolve().parents[1]/'infra/gcp/backup_history.py')
MODULE=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(MODULE)

class Reply:
    def __init__(self,body,error=False):self.body=body;self.error=error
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
            self.assertTrue(result['object'].startswith('backups/'))
            restored=sqlite3.connect(':memory:');restored.executescript(gzip.decompress(fake.payload).decode())
            self.assertEqual(restored.execute('SELECT value FROM searches').fetchall(),[('keep',)])
            self.assertEqual(conn.execute('SELECT value FROM searches').fetchall(),[('keep',)])
            self.assertEqual(list((root/'work').iterdir()),[])
            conn.close();restored.close()
    def test_upload_failure_leaves_source_and_cleans_scratch(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);db=root/'history.sqlite'
            with sqlite3.connect(db) as c:c.execute('CREATE TABLE searches (value INTEGER)')
            with self.assertRaises(RuntimeError):MODULE.backup(db,root/'work','b','','uniform',FakeCloud(True))
            with sqlite3.connect(db) as c:self.assertEqual(c.execute('SELECT count(*) FROM searches').fetchone()[0],0)
            self.assertEqual(list((root/'work').iterdir()),[])

if __name__=='__main__':unittest.main()
