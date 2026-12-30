import hashlib
import io
import json
import sqlite3
import subprocess
import zipfile
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from scripts import deploy_gcp_app as cli
from infra.gcp import release_command as command


class RevisionArtifactTest(unittest.TestCase):
    def test_retry_after_partial_upload_and_record_same_content_from_two_revisions(self):
        bucket = mock.Mock(name='bucket')
        bucket.name = 'example-apps'
        digest = 'd'*64
        bundle_name = f'apps/{digest}/app.tar.gz'
        first = 'a'*40
        second = 'b'*40
        first_record = f'apps/{digest}/revisions/{first}.json'
        second_record = f'apps/{digest}/revisions/{second}.json'
        objects = {}

        def blob(name):
            obj = mock.Mock()
            obj.generation = 123

            def upload(filename, *, if_generation_match):
                self.assertEqual(if_generation_match, 0)
                if name in objects:
                    raise cli.PreconditionFailed('already present')
                if name == first_record and not fail_once:
                    fail_once.append(name)
                    raise OSError('interrupted')
                objects[name] = Path(filename).read_bytes()

            def download(*, if_generation_match):
                self.assertEqual(if_generation_match, obj.generation)
                return objects[name]

            obj.upload_from_filename.side_effect = upload
            obj.download_as_bytes.side_effect = download
            return obj

        def bundle(revision, temp):
            (temp / 'app.tar.gz').write_bytes(b'app')
            return digest

        fail_once = []
        bucket.blob.side_effect = blob
        bucket.get_blob.side_effect = lambda name: blob(name) if name in objects else None
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with mock.patch.object(cli, 'bundle', side_effect=bundle):
            with self.assertRaises(OSError):
                cli.revision_artifact(bucket, first, temp)
            self.assertEqual(objects, {bundle_name: b'app'})
            uri, digest = cli.revision_artifact(bucket, first, temp)
            self.assertEqual(cli.revision_artifact(bucket, second, temp), (uri, digest))
            self.assertEqual(cli.revision_artifact(bucket, first, temp), (uri, digest))
            for name, commit in ((first_record, first), (second_record, second)):
                self.assertEqual(json.loads(objects[name]), dict(revision=commit, digest=digest, uri=uri))
            objects[bundle_name] = b'wrong'
            with self.assertRaisesRegex(ValueError, 'Stored release file does not match'):
                cli.revision_artifact(bucket, first, temp)
            self.assertEqual(objects[bundle_name], b'wrong')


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

    def test_downloads_bundle_for_successful_push_of_exact_commit(self):
        revision = 'a' * 40
        root = self.config.parent
        archive = b'CI release artifact'
        (root / 'app.tar.gz').write_bytes(archive)
        workflow = dict(attempt=1, headSha=revision, status='completed', conclusion='success')
        responses = [json.dumps([dict(databaseId=123, **workflow)]), json.dumps(workflow)]
        with mock.patch.object(cli.subprocess, 'check_output', side_effect=responses) as inspect, \
                mock.patch.object(cli.subprocess, 'run') as download:
            self.assertEqual(cli.bundle(revision, root), hashlib.sha256(archive).hexdigest())
            self.assertEqual(inspect.call_args_list, [mock.call([
                'gh', 'run', 'list', '--repo', 'jwngr/sdow', '--workflow', 'backend-ci.yml',
                '--branch', 'main', '--event', 'push', '--commit', revision, '--status', 'success',
                '--limit', '1', '--json', 'databaseId,attempt,headSha,status,conclusion',
            ], cwd=cli.ROOT), mock.call([
                'gh', 'run', 'view', '123', '--repo', 'jwngr/sdow',
                '--json', 'attempt,headSha,status,conclusion',
            ], cwd=cli.ROOT)])
            download.assert_called_once_with([
                'gh', 'run', 'download', '123', '--repo', 'jwngr/sdow',
                '--name', 'backend-app-' + revision, '--dir', str(root),
            ], cwd=cli.ROOT, check=True)

    def test_revision_without_matching_ci_never_downloads_another_bundle(self):
        wrong = dict(databaseId=123, attempt=1, headSha='b' * 40, status='completed', conclusion='success')
        for runs in ([], [wrong]):
            with self.subTest(runs=runs), \
                    mock.patch.object(cli.subprocess, 'check_output', return_value=json.dumps(runs)), \
                    mock.patch.object(cli.subprocess, 'run') as download:
                with self.assertRaisesRegex(ValueError, 'No successful Backend CI'):
                    cli.bundle('a' * 40, self.config.parent)
                download.assert_not_called()

    def test_revision_download_rejects_a_concurrent_ci_rerun(self):
        revision = 'a' * 40
        workflow = dict(attempt=1, headSha=revision, status='completed', conclusion='success')
        responses = [
            json.dumps([dict(databaseId=123, **workflow)]),
            json.dumps(dict(workflow, attempt=2, status='in_progress', conclusion='')),
        ]
        with mock.patch.object(cli.subprocess, 'check_output', side_effect=responses), \
                mock.patch.object(cli.subprocess, 'run'):
            with self.assertRaisesRegex(ValueError, 'CI reran'):
                cli.bundle(revision, self.config.parent)

    def test_repeat_upload_reuses_only_identical_artifact(self):
        blob = mock.Mock(generation=7)
        blob.upload_from_filename.side_effect = cli.PreconditionFailed('already exists')
        path = self.config.parent / 'app.tar.gz'
        path.write_bytes(b'bundle')
        bucket = mock.Mock()
        bucket.blob.return_value = blob
        bucket.get_blob.return_value = blob
        blob.download_as_bytes.return_value = b'bundle'
        cli.upload(bucket, path, 'apps/test/app.tar.gz')
        blob.upload_from_filename.assert_called_once_with(str(path), if_generation_match=0)
        blob.download_as_bytes.assert_called_once_with(if_generation_match=7)
        blob.download_as_bytes.return_value = b'wrong'
        with self.assertRaisesRegex(ValueError, 'Stored release file does not match'):
            cli.upload(bucket, path, 'apps/test/app.tar.gz')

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
            active = dict(id='bootstrap')
            loaded = show.return_value + f'\nEnvironment=SDOW_DATA_DIR={command.app.ROOT}/data'
            show.return_value = loaded
            command.verify_cutover(current, True, active)
            with self.assertRaisesRegex(RuntimeError, 'Interrupted'):
                command.verify_cutover(dict(current, pending={}), True, active)
            for setting in (' SDOW_DATA_DIR=/wrong', ' SDOW_GRAPH_PATH=/wrong', ' SDOW_DATABASE=/wrong',
                            '\nUnsetEnvironment=SDOW_DATA_DIR', '\nPassEnvironment=SDOW_GRAPH_PATH',
                            '\nEnvironmentFiles=/unverified'):
                show.return_value = loaded + setting
                with self.subTest(setting=setting), self.assertRaisesRegex(RuntimeError, 'selected dataset'):
                    command.verify_cutover(current, True, active)
            show.return_value = loaded.replace('=no', '=yes')
            with self.assertRaisesRegex(RuntimeError, 'Loaded service'):
                command.verify_cutover(current, True, active)

    def test_payload_and_ssh_failure_are_private(self):
        self.target.update(key='/private/test-key', hosts='/private/test-hosts')
        self.target['probe']['source'] = 'probe-marker'
        failure = subprocess.CompletedProcess([], 42, b'', b'private-ssh-error')
        with mock.patch.object(cli.subprocess, 'run', return_value=failure) as run:
            with self.assertRaisesRegex(RuntimeError, 'exit 42') as error:
                cli.remote(self.target, 'check-cutover', paused=True)
        argv = run.call_args.args[0]
        self.assertNotIn('probe-marker', str(argv))
        self.assertTrue(run.call_args.kwargs['capture_output'])
        with zipfile.ZipFile(io.BytesIO(run.call_args.kwargs['input'])) as archive:
            data = json.loads(archive.read('request.json'))
        self.assertEqual(data['target']['probe'], self.target['probe'])
        self.assertNotIn('key', data['target'])
        for value in ('test-key', 'test-hosts', 'probe-marker', 'private-ssh-error', self.target['bucket']):
            self.assertNotIn(value, str(error.exception))

    def test_ssh_command_reuses_active_multiplexed_tunnel_or_falls_back_to_gcloud(self):
        with mock.patch.object(cli.iap_ssh, 'active_ssh_command', return_value=None):
            fallback = cli.ssh_command(self.target, 'hostname')
        self.assertEqual(fallback[:3], ['gcloud', 'compute', 'ssh'])
        self.assertIn('--tunnel-through-iap', fallback)

        mux_argv = ['ssh', '-T', '-p', '22222', 'operator@127.0.0.1', 'hostname']
        with mock.patch.object(cli.iap_ssh, 'active_ssh_command', return_value=mux_argv) as active:
            reused = cli.ssh_command(self.target, 'hostname')
        active.assert_called_once_with(self.target, 'hostname')
        self.assertEqual(reused, mux_argv)

    def test_candidate_cannot_share_backups_or_be_serving(self):
        request = dict(target=self.target, ip='192.0.2.1', serving_backup='live')
        self.metadata.side_effect = None
        with mock.patch.object(command, 'inspect', return_value=dict(active='bootstrap')), \
                mock.patch.object(command.api, 'check_current'), \
                mock.patch.object(command, 'SERVICE_IP', self.config.parent / 'promotion'), \
                mock.patch.object(command, 'backup_bucket', return_value='live'), \
                mock.patch.object(command, 'initialize_candidate') as seed:
            for action in ('init-candidate', 'restore'):
                self.metadata.return_value = '192.0.2.1'
                with self.assertRaisesRegex(ValueError, 'unpromoted'):
                    command.run(dict(request, action=action))
                self.metadata.return_value = '192.0.2.2'
                with self.assertRaisesRegex(ValueError, 'isolated'):
                    command.run(dict(request, action=action))
            seed.assert_not_called()

    def test_candidate_database_is_created_once_and_never_overwrites_history(self):
        root = self.config.parent
        schema = Path(cli.ROOT / 'sql/createSearchesTable.sql').read_text()
        (root / 'createSearchesTable.sql').write_text(schema)
        with mock.patch.object(command.api, 'CONTROL', root), \
                mock.patch.object(command.api, 'STATE', root / 'state'), \
                mock.patch.object(command.shutil, 'chown'), \
                mock.patch.object(command.subprocess, 'check_output', return_value='inactive'), \
                mock.patch.object(command.subprocess, 'run') as start:
            command.initialize_candidate(dict(active='bootstrap'))
            db = sqlite3.connect(command.api.HISTORY)
            self.assertEqual(db.execute('select count(*) from searches').fetchone()[0], 0)
            db.close()
            with self.assertRaisesRegex(ValueError, 'fresh candidate'):
                command.initialize_candidate(dict(active='bootstrap'))
            start.assert_called_once()
