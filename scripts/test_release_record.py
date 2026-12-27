import contextlib
import hashlib
import io
import json
import unittest
from unittest import mock

from scripts import deploy_gcp_app as cli, release_record as record


class ReleaseRecordTest(unittest.TestCase):
    def setUp(self):
        self.bucket = mock.Mock()
        self.bucket.name = 'test-apps'
        self.ip = '192.0.2.1'
        self.first = self.bundle('bootstrap')
        self.second = self.bundle('upgrade')
        self.before = dict(version=1, project='example', ip=self.ip,
                           active=self.first, previous=None)
        self.target = dict(project='example', bucket=self.bucket.name, id='1')
        self.serving = dict(self.target, id='2')

    def bundle(self, name):
        return dict(uri=f'gs://test-apps/{name}/app.tar.gz',
                    sha256=hashlib.sha256(name.encode()).hexdigest())

    def test_operation_lock_is_exclusive_and_generation_scoped(self):
        lock = self.bucket.blob.return_value
        lock.generation = 7
        with self.assertRaisesRegex(ValueError, 'failed'):
            with record.exclusive(self.bucket):
                raise ValueError('failed')
        lock.upload_from_string.assert_called_once_with(b'busy', if_generation_match=0)
        lock.delete.assert_called_once_with(if_generation_match=7)
        lock.upload_from_string.side_effect = record.PreconditionFailed('busy')
        with self.assertRaisesRegex(RuntimeError, 'already in progress'):
            with record.exclusive(self.bucket):
                self.fail()
        self.assertEqual(lock.delete.call_count, 1)

    def test_read_checks_scope_and_generation(self):
        self.bucket.get_blob.return_value = None
        self.assertEqual(record.read(self.bucket, 'example', allow_missing=True), (None, 0))
        with self.assertRaisesRegex(RuntimeError, 'Missing'):
            record.read(self.bucket, 'example')
        obj = mock.Mock(generation=11)
        self.bucket.get_blob.return_value = obj
        obj.download_as_bytes.return_value = json.dumps(self.before)
        self.assertEqual(record.read(self.bucket, 'example'), (self.before, 11))
        obj.download_as_bytes.assert_called_once_with(if_generation_match=11)
        for fields in [dict(version=2), dict(project='another'), dict(ip='bad'),
                       dict(previous=dict(self.first, sha256='bad')),
                       dict(active=dict(self.first, uri='gs://another/app.tar.gz'))]:
            obj.download_as_bytes.return_value = json.dumps(dict(self.before, **fields))
            with self.assertRaises(ValueError):
                record.read(self.bucket, 'example')

    def test_publish_rotates_only_on_successful_digest_change(self):
        blob = self.bucket.blob.return_value
        blob.download_as_bytes.side_effect = [b'upgrade', b'bootstrap'] * 2 + [b'wrong']
        result = record.publish(self.bucket, 'example', self.ip, self.second, self.before, 7)
        self.assertEqual(result, dict(self.before, active=self.second, previous=self.first))
        self.assertEqual(blob.upload_from_string.call_args.kwargs['if_generation_match'], 7)
        self.assertEqual(record.publish(self.bucket, 'example', self.ip, self.second, result, 8), result)
        with self.assertRaisesRegex(ValueError, 'verification'):
            record.publish(self.bucket, 'example', self.ip, self.first, result, 8)
        self.assertEqual(blob.upload_from_string.call_count, 1)

    def test_clean_replacement_uses_active_without_rotating_previous(self):
        self.bucket.blob.return_value.download_as_bytes.return_value = b'bootstrap'
        with mock.patch.object(cli, 'remote', side_effect=[dict(bucket='live'), {}]) as remote:
            cli.change(self.target, 'restore', self.bucket, self.before, 8, serving=self.serving)
        remote.assert_any_call(self.serving, 'backup-source', ip=self.ip)
        remote.assert_called_with(self.target, 'restore', ip=self.ip, serving_backup='live',
                                       expected=self.first['sha256'], uri=self.first['uri'],
                                       digest=self.first['sha256'])
        self.bucket.blob.return_value.upload_from_string.assert_not_called()

    def test_rollback_uses_durable_previous_even_without_old_disk(self):
        current = dict(self.before, active=self.second, previous=self.first)
        result = dict(ip=self.ip, artifact=self.first)
        with mock.patch.object(cli, 'remote', return_value=result) as remote, \
                mock.patch.object(record, 'publish') as publish:
            cli.change(self.target, 'rollback', self.bucket, current, 8)
        remote.assert_called_once_with(self.target, 'rollback', ip=self.ip,
                                       expected=self.second['sha256'], uri=self.first['uri'],
                                       digest=self.first['sha256'])
        publish.assert_called_once_with(self.bucket, 'example', self.ip, self.first, current, 8)

    def test_lost_ssh_response_never_publishes_and_stale_generation_never_retries(self):
        blob = self.bucket.blob.return_value
        blob.download_as_bytes.side_effect = [b'bootstrap', b'upgrade']
        with mock.patch.object(cli, 'remote', side_effect=OSError):
            with self.assertRaises(OSError):
                cli.change(self.target, 'deploy', self.bucket, self.before, 8, self.second)
        blob.upload_from_string.assert_not_called()
        blob.download_as_bytes.side_effect = [b'bootstrap', b'upgrade', b'upgrade', b'bootstrap']
        blob.upload_from_string.side_effect = record.PreconditionFailed('stale')
        with mock.patch.object(cli, 'remote', return_value=dict(ip=self.ip, artifact=self.second)):
            with self.assertRaisesRegex(RuntimeError, 'publication uncertain'):
                cli.change(self.target, 'deploy', self.bucket, self.before, 8, self.second)
        self.assertEqual(blob.upload_from_string.call_count, 1)

    def test_missing_rollback_source_blocks_deploy_before_activation(self):
        self.bucket.blob.return_value.download_as_bytes.return_value = b'wrong'
        with mock.patch.object(cli, 'remote') as remote:
            with self.assertRaisesRegex(ValueError, 'verification'):
                cli.change(self.target, 'deploy', self.bucket, self.before, 7, self.second)
        remote.assert_not_called()

    def test_unpublished_activation_can_reconcile_without_advancing_record(self):
        with mock.patch.object(cli, 'remote', return_value={}) as remote:
            cli.change(self.target, 'reconcile', self.bucket, self.before, 8)
        remote.assert_called_once_with(self.target, 'reconcile', ip=self.ip,
                                       expected=self.first['sha256'], uri=self.first['uri'],
                                       digest=self.first['sha256'])
        self.bucket.blob.assert_not_called()

    def test_bad_incoming_object_blocks_warm_restore_or_deploy(self):
        with mock.patch.object(cli, 'remote') as remote:
            for action in ('restore', 'deploy'):
                self.bucket.blob.return_value.download_as_bytes.return_value = b'corrupt'
                with self.assertRaisesRegex(ValueError, 'verification'):
                    cli.change(self.target, action, self.bucket, self.before, 7, self.first,
                               serving=self.serving)
        remote.assert_called_once_with(self.serving, 'backup-source', ip=self.ip)

    def test_missing_or_corrupt_predecessor_is_disabled_then_repaired(self):
        for failure in (record.NotFound('missing'), b'corrupt'):
            blob = self.bucket.blob.return_value
            blob.download_as_bytes.side_effect = [b'upgrade', failure, b'upgrade', b'bootstrap']
            with contextlib.redirect_stderr(io.StringIO()) as warning:
                degraded = record.publish(self.bucket, 'example', self.ip, self.second, self.before, 7)
            self.assertIn('No verified rollback', warning.getvalue())
            self.assertIsNone(degraded['previous'])
            self.assertEqual(degraded['unavailable_previous'], self.first)
            with self.assertRaisesRegex(ValueError, 'No previous'):
                cli.change(self.target, 'rollback', self.bucket, degraded, 8)
            repaired = record.publish(self.bucket, 'example', self.ip, self.second, degraded, 8)
            self.assertEqual(repaired, dict(self.before, active=self.second, previous=self.first))

    def test_transient_storage_failure_never_discards_rollback(self):
        blob = self.bucket.blob.return_value
        blob.download_as_bytes.side_effect = [b'upgrade', TimeoutError]
        with self.assertRaises(TimeoutError):
            record.publish(self.bucket, 'example', self.ip, self.second, self.before, 7)
        blob.upload_from_string.assert_not_called()

    def test_candidate_requires_distinct_serving_identity_in_same_deployment(self):
        for source in (self.target, dict(self.serving, bucket='other'), dict(self.serving, project='other')):
            with mock.patch.object(cli, 'remote') as remote, self.assertRaises(ValueError):
                cli.change(self.target, 'init-candidate', self.bucket, self.before, 1, serving=source)
            remote.assert_not_called()
