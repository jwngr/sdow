import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from infra.gcp import dataset_stage as stage, release_command as command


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

        # The staging code is normally run as root; simulate file ownership in this unit test.
        original_stat = Path.stat

        def stat(path, *args, **kwargs):
            result = original_stat(path, *args, **kwargs)
            values = list(result)
            values[4] = 0
            return type(result)(values)

        self.enterContext(mock.patch.object(Path, 'stat', stat))

    def test_identifier_validates_both_digests(self):
        self.assertEqual(stage.identifier(self.graph, self.metadata),
                         hashlib.sha256((self.graph + self.metadata).encode()).hexdigest())
        with self.assertRaises(ValueError):
            stage.identifier('../x', self.metadata)

    def test_prepare_downloads_and_rechecks_reused_files(self):
        def fetch(uri, digest, path):
            self.assertTrue(path.parents[2].name.startswith('sdow-download-'))
            path.write_bytes(b'graph' if uri.endswith('graph.bin.gz') else b'metadata')
        with mock.patch.object(stage.app, 'fetch', side_effect=fetch) as download:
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

    def test_paused_destination_rechecks_managed_files_before_cutover(self):
        active = dict(id=stage.identifier(self.graph, self.metadata), graph=self.graph, metadata=self.metadata)
        folder = stage.directory(active)
        folder.mkdir(parents=True)
        request = dict(action='check-cutover', target={'digests': {'app': 'a'*64}}, paused=True, destination=True)
        self.enterContext(mock.patch.object(command, 'inspect', return_value=dict(active='bootstrap')))
        self.enterContext(mock.patch.object(command.dataset, 'state', return_value=dict(active=active)))
        self.enterContext(mock.patch.object(command.dataset, 'check_configuration'))
        self.enterContext(mock.patch.object(command, 'verify_cutover'))
        graph, metadata = folder / 'graph.bin', folder / 'metadata.sqlite'
        for path, content in [(graph, b'graph'), (metadata, b'metadata')]:
            path.write_bytes(content)
            path.chmod(0o444)
        self.assertEqual(command.run(request)['dataset'], active)
        graph.unlink()
        with self.assertRaisesRegex(ValueError, 'Invalid dataset file'):
            command.run(request)
        graph.write_bytes(b'gr')
        graph.chmod(0o444)
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            command.run(request)
        graph.unlink()
        graph.write_bytes(b'graph')
        graph.chmod(0o444)
        metadata.unlink()
        metadata.write_bytes(b'METADATA')
        metadata.chmod(0o444)
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            command.run(request)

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
