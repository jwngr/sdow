import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from scripts import deploy_gcp_app as cli
from infra.gcp import release_command as command


class CommandTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = dict(project='example', instance='example-api', zone='us-central1-c',
                           id='123', user='operator', bucket='example-apps',
                           key='key', hosts='hosts', digests=dict(app='a'*64, graph='b'*64, metadata='c'*64),
                           probe=dict(source='A', target='B', path=[1, 2]))
        self.config = root / 'target.json'
        self.config.write_text(json.dumps(self.target))
        self.enterContext(mock.patch.object(command.app, 'ROOT', root))
        self.enterContext(mock.patch.object(command.api, 'HISTORY', root / 'history'))
        self.metadata = self.enterContext(mock.patch.object(command, 'metadata'))
        self.metadata.side_effect = ['example', 'zones/us-central1-c', 'example-api', '123',
                                     "export SDOW_ARTIFACT_BUCKET='example-apps'"]
        (root / '.ready').write_text(json.dumps(dict(digests=self.target['digests'],
                                                    sizes={'graph.bin': 1, 'metadata.sqlite': 1})))
        (root / 'data').mkdir()
        for name in ('graph.bin', 'metadata.sqlite'):
            (root / 'data' / name).write_bytes(b'x')

    def test_wrong_vm_bucket_or_dataset(self):
        for key in ('id', 'bucket', 'digests'):
            with self.subTest(key=key):
                self.metadata.side_effect = ['example', 'zones/us-central1-c', 'example-api', '123',
                                             "export SDOW_ARTIFACT_BUCKET='example-apps'"]
                with self.assertRaises(ValueError):
                    command.inspect(dict(self.target, **{key: 'wrong'}))

    def test_dry_run_does_not_contact_cloud(self):
        with mock.patch('sys.argv', ['cli', 'deploy', '--target', str(self.config),
                                     '--dry-run', '--artifact', 'gs://example-apps/a/app.tar.gz#' + 'a'*64]), \
                mock.patch.object(cli, 'remote') as remote, mock.patch.object(cli, 'upload') as upload:
            cli.main()
            remote.assert_not_called()
            upload.assert_not_called()

    def test_failed_preflight_never_uploads(self):
        with mock.patch('sys.argv', ['cli', 'deploy', '--target', str(self.config), '--revision', 'HEAD']), \
                mock.patch.object(cli.subprocess, 'check_output', return_value='a'*40), \
                mock.patch.object(cli, 'remote', side_effect=ValueError), \
                mock.patch.object(cli, 'upload') as upload:
            with self.assertRaises(ValueError):
                cli.main()
            upload.assert_not_called()

    def test_missing_or_stale_backup(self):
        marker = command.api.HISTORY.parent / 'last_backup.json'
        with self.assertRaises(FileNotFoundError):
            command.check_backup()
        marker.write_text(json.dumps(dict(timestamp=1, generation='123')))
        with self.assertRaises(RuntimeError):
            command.check_backup()

    def test_stale_marker_is_insufficient_to_publish(self):
        self.metadata.side_effect = None
        self.metadata.return_value = '192.0.2.2'
        with mock.patch.object(command, 'SERVICE_IP') as marker:
            marker.read_text.return_value = '192.0.2.1'
            with self.assertRaisesRegex(ValueError, 'active service IP'):
                command.serving_ip(None)
            marker.read_text.return_value = '192.0.2.2'
            with self.assertRaisesRegex(ValueError, 'active service IP'):
                command.serving_ip('192.0.2.1')

    def test_reconcile_unhealthy_unpublished_release_uses_rollback_path(self):
        sha = 'b'*64
        request = dict(action='reconcile', target=self.target, expected=sha, digest=sha,
                       ip='192.0.2.1', uri='gs://example-apps/apps/release/app.tar.gz')
        with mock.patch.object(command, 'inspect', return_value=dict(active='a'*64)), \
                mock.patch.object(command, 'serving_ip') as serving, \
                mock.patch.object(command.api, 'check_current'), \
                mock.patch.object(command.app, 'prepare'), \
                mock.patch.object(command.api, 'activate') as activate, \
                mock.patch.object(command.api, 'state', return_value=dict(active=sha)):
            command.run(request)
        serving.assert_called_once_with(request['ip'])
        activate.assert_called_once_with(sha, self.target['probe'], rollback=True)

    def test_paused_cutover_requires_loaded_unit_and_recorded_override(self):
        with mock.patch.object(command.api, 'CONTROL', self.config.parent), \
                mock.patch.object(command.api, 'OVERRIDE', self.config.parent / 'override'), \
                mock.patch.object(command.subprocess, 'check_output') as show:
            (command.api.CONTROL / 'cutover-paused').touch()
            current = dict(active='bootstrap')
            show.return_value = f'WorkingDirectory={command.app.ROOT}\nNeedDaemonReload=no\nActiveState=inactive'
            command.verify_cutover(current, True)
            with self.assertRaisesRegex(RuntimeError, 'Interrupted'):
                command.verify_cutover(dict(current, pending={}), True)
            show.return_value = show.return_value.replace('=no', '=yes')
            with self.assertRaisesRegex(RuntimeError, 'Loaded service'):
                command.verify_cutover(current, True)
