import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from infra.gcp import dataset_stage as stage


class DatasetStageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.graph = hashlib.sha256(b'graph').hexdigest()
        self.metadata = hashlib.sha256(b'metadata').hexdigest()
        self.enterContext(mock.patch.object(stage.app, 'ROOT', self.root))
        self.enterContext(mock.patch.object(stage, 'MIN_FREE_BYTES', 0))
        (self.root / '.ready').write_text('{"digests":{"app":"bootstrap"}}')

    def test_identifier_validates_both_digests(self):
        self.assertEqual(stage.identifier(self.graph, self.metadata),
                         hashlib.sha256((self.graph + self.metadata).encode()).hexdigest())
        with self.assertRaises(ValueError):
            stage.identifier('../x', self.metadata)

    def test_prepare_downloads_and_rechecks_reused_files(self):
        def fetch(uri, digest, path):
            self.assertTrue(path.parents[2].name.startswith('sdow-download-'))
            path.write_bytes(b'graph' if uri.endswith('graph.bin.gz') else b'metadata')
        # The staging code is normally run as root; simulate file ownership in this unit test.
        original_stat = Path.stat

        def stat(path, *args, **kwargs):
            result = original_stat(path, *args, **kwargs)
            values = list(result)
            values[4] = 0
            return type(result)(values)

        with mock.patch.object(stage.app, 'fetch', side_effect=fetch) as download, mock.patch.object(Path, 'stat', stat):
            result = stage.prepare('bucket', 'prefix', self.graph, self.metadata)
            self.assertEqual(result.parent.name, stage.identifier(self.graph, self.metadata))
            self.assertEqual(download.call_count, 2)
            stage.prepare('bucket', 'prefix', self.graph, self.metadata)
            self.assertEqual(download.call_count, 2)
            with self.assertRaisesRegex(ValueError, 'original verified'):
                stage.prepare('bucket', 'typo', self.graph, self.metadata)
            (result / 'graph.bin').chmod(0o644)
            (result / 'graph.bin').write_bytes(b'bad')
            (result / 'graph.bin').chmod(0o444)
            with self.assertRaisesRegex(ValueError, 'checksum'):
                stage.prepare('bucket', 'prefix', self.graph, self.metadata)

    def test_preflight_uses_isolated_history_and_graph_verification(self):
        settings = 'SDOW_RUST_MAX_WORKER_MIB=256 SDOW_RUST_MAX_POOL_MIB=384 OTHER=secret SDOW_OFFLINE=0'
        self.enterContext(mock.patch.object(stage.subprocess, 'check_output', return_value=settings))
        with mock.patch.object(stage.shutil, 'chown'), mock.patch.object(stage.subprocess, 'run') as run:
            stage.preflight(self.root / 'release', self.root / 'dataset',
                            {'source': 'A', 'target': 'B', 'path': [1, 2]})
        args, kwargs = run.call_args
        self.assertEqual(args[0][:4], ['/usr/sbin/runuser', '-u', 'sdowtrial', '--'])
        self.assertEqual(kwargs['env']['SDOW_RUST_MAX_WORKER_MIB'], '256')
        self.assertEqual(kwargs['env']['SDOW_RUST_MAX_POOL_MIB'], '384')
        self.assertNotIn('OTHER', kwargs['env'])
        self.assertEqual(kwargs['env']['SDOW_OFFLINE'], '1')
        self.assertEqual(kwargs['env']['SDOW_VERIFY_GRAPH'], '1')
        self.assertNotEqual(Path(kwargs['env']['SDOW_SEARCHES_DATABASE']).parent, self.root / 'dataset')
        self.assertTrue(kwargs['check'])


if __name__ == '__main__':
    unittest.main()
