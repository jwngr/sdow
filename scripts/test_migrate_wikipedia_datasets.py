import copy
import unittest
from types import SimpleNamespace
from unittest import mock

import migrate_wikipedia_datasets as migration
from dataset_storage import PACKED


def obj(name, tier='STANDARD'):
    return SimpleNamespace(name=name, size=100, crc32c='checksum', generation=123, storage_class=tier,
                           cache_control='no-store')


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.bucket = mock.Mock()
        self.bucket.name = 'example'
        self.files = {f'dumps/20261201/{name}': obj(f'dumps/20261201/{name}') for name in PACKED}
        for name in ('sdow.sqlite.gz', 'output.txt'):
            key = 'dumps/20180201/' + name
            self.files[key] = obj(key)
        self.bucket.list_blobs.side_effect = lambda prefix: [v for k, v in self.files.items() if k.startswith(prefix)]
        self.bucket.get_blob.side_effect = self.files.get
        self.report = migration.plan(self.bucket)
        self.mapping = migration.destinations(self.report['objects'])

    def populate(self):
        for target, tier in self.mapping.values():
            self.files[target] = obj(target, tier)

    def test_dry_run(self):
        self.assertEqual(self.mapping['dumps/20180201/output.txt'], ('archive/20180201/output.txt', 'COLDLINE'))
        self.assertEqual(self.mapping['dumps/20261201/graph.bin.gz'], ('latest/graph.bin.gz', 'STANDARD'))
        self.assertEqual(list(self.mapping.values())[-1][0], 'latest/SHA256SUMS')
        self.bucket.blob.assert_not_called()
        self.bucket.delete_blob.assert_not_called()

    def test_invalid_mapping(self):
        for name in ('dumps/20180201/searches.sqlite', 'dumps/20250230/output.txt',
                     'dumps/20270101/manifest.json', 'dumps/20250101/output.txt'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                migration.destinations(dict(self.report['objects'], **{name: dict(size=1, crc32c='a')}))
        del self.files['dumps/20261201/graph.bin.gz']
        with self.assertRaises(ValueError):
            migration.plan(self.bucket)

    def test_guard_against_drift(self):
        self.populate()
        for name, field in [('latest/metadata.sqlite.gz', 'crc32c'), ('latest/SHA256SUMS', 'cache_control'), ('latest/manifest.json', 'size'),
                            ('dumps/20261201/SHA256SUMS', 'generation'),
                            ('archive/20180201/sdow.sqlite.gz', 'storage_class')]:
            original = copy.copy(self.files[name])
            setattr(self.files[name], field, 'changed')
            for action in ('verify', 'copy', 'cleanup'):
                with self.subTest(name=name, action=action), self.assertRaises(ValueError):
                    migration.execute(self.bucket, self.report, action)
            self.files[name] = original
        self.bucket.delete_blob.assert_not_called()
        self.bucket.blob.assert_not_called()

    def test_copy_is_resumable_and_conditional(self):
        self.populate()
        target = 'latest/graph.bin.gz'
        expected = self.files.pop(target)

        def rewrite(source, token, if_generation_match, if_source_generation_match):
            self.assertEqual((if_generation_match, if_source_generation_match), (0, 123))
            if not token:
                return 'continue', 50, 100
            self.files[target] = expected
            return None, 100, 100

        self.bucket.blob.return_value.rewrite.side_effect = rewrite
        migration.execute(self.bucket, self.report, 'copy')
        migration.execute(self.bucket, self.report, 'copy')
        self.bucket.blob.assert_called_once_with(target)
        self.bucket.delete_blob.assert_not_called()

    def test_cleanup_requires_all_copies_and_only_deletes_reviewed_generations(self):
        self.populate()
        del self.files['latest/SHA256SUMS']
        with self.assertRaises(ValueError):
            migration.execute(self.bucket, self.report, 'cleanup')
        self.bucket.delete_blob.assert_not_called()
        self.populate()
        del self.files['dumps/20180201/output.txt']

        def delete(name, if_generation_match):
            self.assertIn(name, self.report['objects'])
            self.assertEqual(if_generation_match, 123)
            del self.files[name]

        self.bucket.delete_blob.side_effect = delete
        migration.execute(self.bucket, self.report, 'cleanup')
        self.assertEqual(len(self.files), 6)
        migration.execute(self.bucket, self.report, 'verify')
        del self.files['latest/manifest.json']
        with self.assertRaises(ValueError):
            migration.execute(self.bucket, self.report, 'verify')
