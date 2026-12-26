import base64
import getpass
import hashlib
import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import cutover_history as cutover


class FakeStorage:
    """Small fake of gcloud's private, generation-pinned object operations."""
    def __init__(self):
        self.objects = {}
        self.next_generation = 100
        self.lose_first_upload_response = False
        self.fail_first_data_download = False
        self.corrupt_data_download = False
        self.data_downloads = 0
        self.upload_flags = []
        self.expected_acl_mode = 'private'
        self.public_access_prevention = 'enforced'

    def __call__(self, args, billing_project, **kwargs):
        if args[:2] == ['buckets', 'describe']:
            return subprocess.CompletedProcess(args, 0, json.dumps({
                'public_access_prevention': self.public_access_prevention,
                'uniform_bucket_level_access': self.expected_acl_mode == 'uniform',
            }), '')
        if args[:2] == ['objects', 'describe']:
            uri = args[2]
            if uri not in self.objects:
                raise subprocess.CalledProcessError(1, args)
            data, generation, metadata = self.objects[uri]
            return subprocess.CompletedProcess(args, 0, json.dumps({
                'size': len(data), 'generation': generation,
                'md5_hash': base64.b64encode(hashlib.md5(data).digest()).decode(),
                'custom_fields': metadata,
            }), '')
        if args[0] != 'cp':
            raise AssertionError(args)
        if args[-1].startswith('gs://'):
            self.upload_flags.append(args)
            assert ('--predefined-acl=private' in args) == (self.expected_acl_mode == 'private')
            assert '--if-generation-match=0' in args
            source, uri = Path(args[-2]), args[-1]
            if uri in self.objects:
                raise subprocess.CalledProcessError(1, args)
            custom = next((a.split('=', 1)[1] for a in args if a.startswith('--custom-metadata=')), '')
            metadata = dict([custom.split('=', 1)]) if custom else {}
            self.objects[uri] = (source.read_bytes(), str(self.next_generation), metadata)
            self.next_generation += 1
            if self.lose_first_upload_response:
                self.lose_first_upload_response = False
                raise subprocess.CalledProcessError(1, args)
            return subprocess.CompletedProcess(args, 0, '', '')
        uri, destination = args[-2], Path(args[-1])
        if '#' not in uri:
            raise AssertionError('download must pin generation')
        name, generation = uri.rsplit('#', 1)
        content, actual_generation, _ = self.objects[name]
        if actual_generation != generation:
            raise subprocess.CalledProcessError(1, args)
        if name.endswith('.sqlite'):
            self.data_downloads += 1
            if self.fail_first_data_download and self.data_downloads == 1:
                destination.write_bytes(content[:64])
                raise subprocess.CalledProcessError(1, args)
            if self.corrupt_data_download:
                destination.write_bytes(content[:-1] + b'x')
                return subprocess.CompletedProcess(args, 0, '', '')
        destination.write_bytes(content)
        return subprocess.CompletedProcess(args, 0, '', '')


class CutoverHistoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / 'source.sqlite'
        self.db = sqlite3.connect(self.source)
        self.addCleanup(self.db.close)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE searches (source_id INTEGER, target_id INTEGER, duration REAL, degrees_count INTEGER, paths_count INTEGER, t TEXT)')
        self.db.execute("INSERT INTO searches VALUES (1, 2, 0.1, 1, 1, 'before')")
        self.db.commit()
        self.storage = FakeStorage()
        self.patcher = mock.patch.object(cutover, 'run_gcloud', side_effect=self.storage)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.sleep = mock.patch.object(cutover.time, 'sleep')
        self.sleep.start()
        self.addCleanup(self.sleep.stop)

    def make_snapshot(self):
        return cutover.snapshot(self.source, self.root, reserve_bytes=0)

    def test_rejects_history_without_timestamp_column(self):
        incomplete = self.root / 'incomplete.sqlite'
        with sqlite3.connect(incomplete) as db:
            db.execute('CREATE TABLE searches (source_id INTEGER, target_id INTEGER, duration REAL, degrees_count INTEGER, paths_count INTEGER)')
        with self.assertRaisesRegex(ValueError, 'expected searches table'):
            cutover.snapshot(incomplete, self.root, reserve_bytes=0)

    def test_snapshot_is_consistent_and_excludes_later_writes(self):
        manifest = self.make_snapshot()
        info = json.loads(manifest.read_text())
        self.db.execute("INSERT INTO searches VALUES (3, 4, 0.2, 1, 1, 'after')")
        self.db.commit()
        self.assertEqual(info['rows'], 1)
        self.assertEqual(cutover.inspect_database(self.root / info['snapshot_name']), 1)
        self.assertEqual(manifest.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.root / info['snapshot_name']).stat().st_mode & 0o777, 0o600)

    def test_stopped_snapshot_checks_before_and_after_copy(self):
        with mock.patch.object(cutover, 'require_stopped') as stopped:
            cutover.snapshot(self.source, self.root, 0, 'sdow.service')
        self.assertEqual(stopped.call_count, 2)

    def test_stopped_snapshot_does_not_publish_if_service_restarts(self):
        with mock.patch.object(cutover, 'require_stopped', side_effect=[None, ValueError('active')]):
            with self.assertRaisesRegex(ValueError, 'active'):
                cutover.snapshot(self.source, self.root, 0, 'sdow.service')
        self.assertFalse(list(self.root.glob('history-*.sqlite')))
        self.assertFalse(list(self.root.glob('history-*.json')))

    def test_publish_recovers_lost_response_and_download_retries(self):
        manifest = self.make_snapshot()
        self.storage.lose_first_upload_response = True
        ref = cutover.publish(manifest, 'test-private-bucket', 'billing-project')
        self.assertRegex(ref, r'\.json#[0-9]+$')
        self.storage.fail_first_data_download = True
        destination = self.root / 'candidate.sqlite'
        with mock.patch.object(cutover, 'require_stopped') as stopped:
            info = cutover.install(ref, destination, 'sdow.service', getpass.getuser(), 'billing-project', 3, False)
        self.assertEqual(info['rows'], 1)
        self.assertEqual(cutover.inspect_database(destination), 1)
        self.assertEqual(self.storage.data_downloads, 2)
        self.assertEqual(stopped.call_count, 2)
        self.assertTrue(all('--predefined-acl=private' in x for x in self.storage.upload_flags))

    def test_uniform_bucket_upload_and_restore(self):
        self.storage.expected_acl_mode = 'uniform'
        ref = cutover.publish(self.make_snapshot(), 'test-private-bucket', '', acl_mode='uniform')
        destination = self.root / 'uniform.sqlite'
        with mock.patch.object(cutover, 'require_stopped'):
            cutover.install(ref, destination, 'sdow.service', getpass.getuser(), '', 3, False)
        self.assertEqual(cutover.inspect_database(destination), 1)
        self.assertTrue(all('--predefined-acl=private' not in x for x in self.storage.upload_flags))

    def test_publish_rejects_bucket_without_public_access_prevention(self):
        self.storage.expected_acl_mode = 'uniform'
        self.storage.public_access_prevention = 'inherited'
        with self.assertRaisesRegex(ValueError, 'public access prevention'):
            cutover.publish(self.make_snapshot(), 'test-public-bucket', '', acl_mode='uniform')
        self.assertEqual(self.storage.objects, {})

    def test_publish_rechecks_bucket_before_manifest_upload(self):
        self.storage.expected_acl_mode = 'uniform'
        original = self.storage.__call__
        def change_after_upload(args, billing_project, **kwargs):
            result = original(args, billing_project, **kwargs)
            if args[0] == 'cp' and args[-1].endswith('.sqlite'):
                self.storage.public_access_prevention = 'inherited'
            return result
        with mock.patch.object(cutover, 'run_gcloud', side_effect=change_after_upload):
            with self.assertRaisesRegex(ValueError, 'public access prevention'):
                cutover.publish(self.make_snapshot(), 'test-private-bucket', '', acl_mode='uniform')
        self.assertEqual(len(self.storage.objects), 1)

    def test_publish_rejects_access_mode_mismatch(self):
        self.storage.expected_acl_mode = 'private'
        with self.assertRaisesRegex(ValueError, 'access mode'):
            cutover.publish(self.make_snapshot(), 'test-private-bucket', '', acl_mode='uniform')
        self.assertEqual(self.storage.objects, {})

    def test_publish_fails_closed_if_bucket_metadata_is_unavailable(self):
        def denied(args, billing_project, **kwargs):
            if args[:2] == ['buckets', 'describe']:
                raise subprocess.CalledProcessError(1, args)
            return self.storage(args, billing_project, **kwargs)
        with mock.patch.object(cutover, 'run_gcloud', side_effect=denied):
            with self.assertRaises(subprocess.CalledProcessError):
                cutover.publish(self.make_snapshot(), 'test-private-bucket', '')
        self.assertEqual(self.storage.objects, {})

    def test_corrupt_or_partial_transfer_never_replaces_existing_database(self):
        ref = cutover.publish(self.make_snapshot(), 'test-private-bucket', '')
        destination = self.root / 'existing.sqlite'
        destination.write_bytes(b'keep this existing file')
        self.storage.corrupt_data_download = True
        with mock.patch.object(cutover, 'require_stopped'):
            with self.assertRaisesRegex(RuntimeError, 'checksum'):
                cutover.install(ref, destination, 'sdow.service', getpass.getuser(), '', 2, True)
        self.assertEqual(destination.read_bytes(), b'keep this existing file')
        self.assertFalse(list(self.root.glob('.sdow-install-*')))

    def test_active_service_and_existing_journal_refuse_install(self):
        ref = cutover.publish(self.make_snapshot(), 'test-private-bucket', '')
        destination = self.root / 'candidate.sqlite'
        with mock.patch.object(cutover, 'require_stopped', side_effect=ValueError('active')):
            with self.assertRaisesRegex(ValueError, 'active'):
                cutover.install(ref, destination, 'sdow.service', getpass.getuser(), '', 3, False)
        Path(str(destination) + '-wal').touch()
        with mock.patch.object(cutover, 'require_stopped'):
            with self.assertRaisesRegex(ValueError, 'journal'):
                cutover.install(ref, destination, 'sdow.service', getpass.getuser(), '', 3, False)
        self.assertFalse(destination.exists())

    def test_rejects_unpinned_manifest(self):
        with self.assertRaisesRegex(ValueError, 'generation'):
            cutover.install('gs://test-private-bucket/cutovers/example.json', self.root / 'x',
                            'sdow.service', getpass.getuser(), '', 3, False)


if __name__ == '__main__':
    unittest.main()
