import contextlib
import hashlib
import gzip
import json
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import publish_wikipedia_dataset as publisher


class PublishDatasetTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        graph = struct.pack('<II4Q', 1, 0, 0, 0, 0, 0)
        (self.root / 'graph.bin').write_bytes(graph)
        digest = hashlib.sha256(graph).hexdigest()
        (self.root / 'manifest.json').write_text(json.dumps({
            'source': {'wiki': 'enwiki', 'date': '20261201'},
            'graph_sha256': digest, 'nodes_in_id_range': 1, 'edges': 0,
        }))
        with contextlib.closing(sqlite3.connect(self.root / 'metadata.sqlite')) as db, db:
            db.executescript('''CREATE TABLE pages(id INTEGER, title TEXT, is_redirect INTEGER);
                CREATE TABLE redirects(source_id INTEGER, target_id INTEGER);
                CREATE TABLE packed_dataset_info(wiki TEXT);
                CREATE TABLE packed_graph_info(nodes INTEGER, edges INTEGER, sha256 TEXT);
                INSERT INTO packed_dataset_info VALUES ('enwiki');''')
            db.execute('INSERT INTO packed_graph_info VALUES (1, 0, ?)', (digest,))

    def test_source_date_matches_manifest_when_present(self):
        self.assertEqual(publisher.validate(self.root)[0], '20261201')
        with contextlib.closing(sqlite3.connect(self.root / 'metadata.sqlite')) as db, db:
            db.execute('CREATE TABLE packed_source_info(dump_date TEXT)')
            db.execute("INSERT INTO packed_source_info VALUES ('20261201')")
        self.assertEqual(publisher.validate(self.root)[0], '20261201')
        with contextlib.closing(sqlite3.connect(self.root / 'metadata.sqlite')) as db, db:
            db.execute("UPDATE packed_source_info SET dump_date = '20261101'")
        with self.assertRaisesRegex(ValueError, 'dump date does not match'):
            publisher.validate(self.root)
        with contextlib.closing(sqlite3.connect(self.root / 'metadata.sqlite')) as db, db:
            db.execute("UPDATE packed_source_info SET dump_date = '20261201'")
            db.execute("INSERT INTO packed_source_info VALUES ('20261201')")
        with self.assertRaisesRegex(ValueError, 'dump date does not match'):
            publisher.validate(self.root)

    def test_compact_metadata_is_accepted(self):
        with contextlib.closing(sqlite3.connect(self.root / 'metadata.sqlite')) as db, db:
            from sdow.title_hash import register_title_hash
            register_title_hash(db)
            db.executescript("""
                DROP TABLE pages;
                DROP TABLE redirects;
                CREATE TABLE pages(id INTEGER PRIMARY KEY, title TEXT NOT NULL, is_redirect INTEGER NOT NULL, target_id INTEGER);
                CREATE INDEX pages_title_hash_index ON pages(title_hash(title));
            """)
        self.assertEqual(publisher.validate(self.root)[0], '20261201')

        with contextlib.closing(sqlite3.connect(self.root / 'metadata.sqlite')) as db, db:
            db.executescript('''
                DROP INDEX pages_title_hash_index;
                CREATE INDEX pages_title_hash_index ON pages(title);
            ''')
        with self.assertRaisesRegex(ValueError, 'compact title index'):
            publisher.validate(self.root)

    def test_manifest_must_match_graph_format(self):
        path = self.root / 'manifest.json'
        manifest = json.loads(path.read_bytes())
        manifest['format'] = 'sdow-packed-v2'
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'Manifest format'):
            publisher.validate(self.root)
        block = struct.pack('<IIIQI', 0, 0, 0, 0, 0)
        graph = struct.pack('<8sII', b'\0\0\0\0SDW2', 1, 0) + block * 2
        (self.root / 'graph.bin').write_bytes(graph)
        manifest['graph_sha256'] = hashlib.sha256(graph).hexdigest()
        path.write_text(json.dumps(manifest))
        with contextlib.closing(sqlite3.connect(self.root / 'metadata.sqlite')) as db, db:
            db.execute('CREATE TABLE unicode_title_keys(title_key TEXT, page_id INTEGER)')
            db.execute('UPDATE packed_graph_info SET sha256 = ?', (manifest['graph_sha256'],))
        self.assertEqual(publisher.validate(self.root)[1], manifest['graph_sha256'])
        with contextlib.closing(sqlite3.connect(self.root / 'metadata.sqlite')) as db, db:
            db.execute('ALTER TABLE unicode_title_keys ADD COLUMN extra TEXT')
        with self.assertRaisesRegex(ValueError, 'Unexpected columns'):
            publisher.validate(self.root)

    def test_uploads_only_dataset_files_with_checksum_marker_last(self):
        contents = {}
        bucket = mock.Mock()
        bucket.list_blobs.return_value = []
        uploaded = {}

        def blob(key):
            obj = mock.Mock()
            obj.name = key

            def upload(filename, if_generation_match, checksum):
                self.assertEqual(if_generation_match, 0)
                self.assertEqual(checksum, 'crc32c')
                path = Path(filename)
                contents[key] = path.read_bytes()
                info = publisher.fingerprint(path)
                obj.size, obj.crc32c = info['size'], info['crc32c']
                uploaded[key] = obj

            obj.upload_from_filename = upload
            return obj

        bucket.blob.side_effect = blob
        bucket.get_blob.side_effect = uploaded.get
        with mock.patch.object(publisher, 'open_bucket', return_value=bucket), \
             mock.patch.object(publisher, 'copy_once') as archive_copy:
            dest = publisher.publish(self.root, 'example', 'billing')
            self.assertEqual(dest, 'gs://example/latest/')
            self.assertEqual(list(contents), ['latest/graph.bin.gz', 'latest/metadata.sqlite.gz',
                                              'latest/manifest.json', 'latest/SHA256SUMS'])
            self.assertEqual([call.args[2] for call in archive_copy.call_args_list], [
                'archive/20261201/' + name for name in
                ('manifest.json', 'graph.bin.gz', 'metadata.sqlite.gz', 'SHA256SUMS')])
            self.assertTrue(all(call.args[3] == 'COLDLINE' for call in archive_copy.call_args_list))
            self.assertEqual(gzip.decompress(contents['latest/graph.bin.gz']), (self.root / 'graph.bin').read_bytes())
            self.assertEqual(gzip.decompress(contents['latest/metadata.sqlite.gz']), (self.root / 'metadata.sqlite').read_bytes())
            manifest_hash = hashlib.sha256(contents['latest/manifest.json']).hexdigest()
            self.assertIn(f'{manifest_hash}  manifest.json\n'.encode(), contents['latest/SHA256SUMS'])
            del uploaded['latest/SHA256SUMS']
            bucket.list_blobs.side_effect = lambda prefix: list(uploaded.values()) if prefix == 'latest/' else []
            contents.clear()
            publisher.publish(self.root, 'example', 'billing')
            self.assertEqual(list(contents), ['latest/SHA256SUMS'])

    def test_retry_same_completed_latest_only_when_all_files_match(self):
        bucket = mock.Mock()
        files = {name: {'size': 100, 'crc32c': 'sum-' + name} for name in publisher.PACKED}
        current = {}
        for name in publisher.PACKED:
            obj = mock.Mock(size=files[name]['size'], crc32c=files[name]['crc32c'],
                            storage_class='STANDARD', cache_control='no-store')
            obj.name = 'latest/' + name
            current[obj.name] = obj
        current['latest/manifest.json'].download_as_bytes.return_value = json.dumps({
            'source': {'date': '20261201'},
        }).encode()
        bucket.list_blobs.side_effect = lambda prefix: current.values() if prefix == 'latest/' else []
        self.assertEqual(publisher.rotate(bucket, '20261201', files), current)
        bucket.delete_blob.assert_not_called()
        files['metadata.sqlite.gz']['crc32c'] = 'different'
        with self.assertRaisesRegex(ValueError, 'newer'):
            publisher.rotate(bucket, '20261201', files)
        bucket.delete_blob.assert_not_called()

    def test_interrupted_archive_resumes_after_latest_is_published(self):
        bucket = mock.Mock()
        objects = {}
        failed = False

        def blob(key):
            obj = mock.Mock(name=key, generation=123, cache_control='no-store')
            obj.name = key

            def upload(filename, if_generation_match, checksum):
                data = Path(filename).read_bytes()
                info = publisher.fingerprint(Path(filename))
                obj.size, obj.crc32c = info['size'], info['crc32c']
                obj.download_as_bytes.return_value = data
                objects[key] = obj

            obj.upload_from_filename = upload
            return obj

        def copy(_bucket, source, key, storage_class):
            nonlocal failed
            if key.endswith('metadata.sqlite.gz') and not failed:
                failed = True
                raise RuntimeError('interrupted archive')
            existing = objects.get(key)
            if existing:
                publisher.verify_copy({'size': source.size, 'crc32c': source.crc32c}, existing, storage_class)
                return
            archived = mock.Mock(size=source.size, crc32c=source.crc32c,
                                 storage_class=storage_class, generation=456)
            archived.name = key
            archived.download_as_bytes.return_value = source.download_as_bytes()
            objects[key] = archived

        bucket.blob.side_effect = blob
        bucket.get_blob.side_effect = objects.get
        bucket.list_blobs.side_effect = lambda prefix: [o for k, o in objects.items() if k.startswith(prefix)]
        with mock.patch.object(publisher, 'open_bucket', return_value=bucket), \
             mock.patch.object(publisher, 'copy_once', side_effect=copy):
            with self.assertRaisesRegex(RuntimeError, 'interrupted archive'):
                publisher.publish(self.root, 'example', 'billing')
            self.assertIn('latest/SHA256SUMS', objects)
            self.assertNotIn('archive/20261201/SHA256SUMS', objects)
            publisher.publish(self.root, 'example', 'billing')
            # A retry after the archive completed must also remain harmless.
            publisher.publish(self.root, 'example', 'billing')
        self.assertEqual({k for k in objects if k.startswith('archive/')},
                         {'archive/20261201/' + name for name in publisher.PACKED})
        bucket.delete_blob.assert_not_called()

    def test_conflicting_target_archive_is_rejected_before_latest_changes(self):
        bucket = mock.Mock()
        conflicting = mock.Mock(size=1, crc32c='other', storage_class='COLDLINE')
        conflicting.name = 'archive/20261201/graph.bin.gz'
        bucket.list_blobs.side_effect = lambda prefix: [conflicting] if prefix == 'archive/' else []
        with mock.patch.object(publisher, 'open_bucket', return_value=bucket), \
             mock.patch.object(publisher, 'rotate') as rotate:
            with self.assertRaisesRegex(ValueError, 'conflicting'):
                publisher.publish(self.root, 'example', 'billing')
        rotate.assert_not_called()
        bucket.delete_blob.assert_not_called()

    def test_refuses_fine_grained_access(self):
        bucket = mock.Mock()
        bucket.iam_configuration.uniform_bucket_level_access_enabled = False
        with self.assertRaisesRegex(ValueError, 'uniform'):
            publisher.rotate(bucket, '20261201', {})
        bucket.delete_blob.assert_not_called()

    def test_archive_rewrite_is_conditional_and_reusable(self):
        bucket = mock.Mock()
        source = mock.Mock(size=100, crc32c='checksum', generation=123)
        key = 'archive/20261201/graph.bin.gz'
        archived = mock.Mock(size=100, crc32c='checksum', storage_class='COLDLINE')
        archived.name = key
        bucket.get_blob.side_effect = [None, archived, archived, archived]
        dest = bucket.blob.return_value
        dest.rewrite.side_effect = [('continue', 50, 100), (None, 100, 100)]

        publisher.copy_once(bucket, source, key, 'COLDLINE')
        publisher.copy_once(bucket, source, key, 'COLDLINE')
        bucket.blob.assert_called_once_with(key)
        self.assertEqual(dest.storage_class, 'COLDLINE')
        self.assertEqual(dest.rewrite.call_args_list, [
            mock.call(source, token=token, if_generation_match=0, if_source_generation_match=123)
            for token in (None, 'continue')])
        archived.crc32c = 'changed'
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            publisher.copy_once(bucket, source, key, 'COLDLINE')

    def test_archive_before_removing_marker(self):
        bucket = mock.Mock()
        current = {}
        for name in publisher.PACKED:
            obj = mock.Mock(generation=123)
            obj.name = 'latest/' + name
            current[obj.name] = obj
        bucket.list_blobs.side_effect = lambda prefix: current.values() if prefix == 'latest/' else []
        current['latest/manifest.json'].download_as_bytes.return_value = (self.root / 'manifest.json').read_bytes()
        with mock.patch.object(publisher, 'copy_once') as copy:
            with self.assertRaisesRegex(ValueError, 'newer'):
                publisher.rotate(bucket, '20261201', {})
            copy.assert_not_called()
            copy.side_effect = ValueError('conflict')
            with self.assertRaisesRegex(ValueError, 'conflict'):
                publisher.rotate(bucket, '20270101', {})
            bucket.delete_blob.assert_not_called()
            copy.reset_mock(side_effect=True)
            publisher.rotate(bucket, '20270101', {})
            self.assertEqual(copy.call_args_list, [
                mock.call(bucket, current['latest/' + name], 'archive/20261201/' + name, 'COLDLINE')
                for name in publisher.PACKED])
            bucket.delete_blob.assert_called_once_with('latest/SHA256SUMS', if_generation_match=123)

    def test_same_date_format_upgrade_archives_old_release_before_marker_removal(self):
        bucket = mock.Mock()
        current = {}
        for name in publisher.PACKED:
            obj = mock.Mock(generation=123, size=100, crc32c='old-' + name)
            obj.name = 'latest/' + name
            current[obj.name] = obj
        bucket.list_blobs.side_effect = lambda prefix: current.values() if prefix == 'latest/' else []
        current['latest/manifest.json'].download_as_bytes.return_value = json.dumps({
            'format': 'sdow-packed-v1', 'source': {'date': '20261201'},
        }).encode()
        files = {name: {'size': 200, 'crc32c': 'new-' + name} for name in publisher.PACKED}
        with mock.patch.object(publisher, 'copy_once') as copy:
            result = publisher.rotate(bucket, '20261201', files, 'sdow-packed-v3')
        self.assertEqual(result, {key: value for key, value in current.items() if key != 'latest/SHA256SUMS'})
        self.assertEqual(copy.call_args_list, [
            mock.call(bucket, current['latest/' + name],
                      'archive/20261201/' + name, 'COLDLINE')
            for name in publisher.PACKED
        ])
        bucket.delete_blob.assert_called_once_with('latest/SHA256SUMS', if_generation_match=123)

    def test_same_date_same_format_still_rejected(self):
        bucket = mock.Mock()
        current = {}
        for name in publisher.PACKED:
            obj = mock.Mock(generation=123)
            obj.name = 'latest/' + name
            current[obj.name] = obj
        bucket.list_blobs.side_effect = lambda prefix: current.values() if prefix == 'latest/' else []
        current['latest/manifest.json'].download_as_bytes.return_value = json.dumps({
            'source': {'date': '20261201'},
        }).encode()
        with mock.patch.object(publisher, 'copy_once') as copy:
            with self.assertRaisesRegex(ValueError, 'newer'):
                publisher.rotate(bucket, '20261201', {}, 'sdow-packed-v1')
        copy.assert_not_called()
        bucket.delete_blob.assert_not_called()

    def test_same_date_format_downgrade_is_rejected(self):
        bucket = mock.Mock()
        current = {}
        for name in publisher.PACKED:
            obj = mock.Mock(generation=123)
            obj.name = 'latest/' + name
            current[obj.name] = obj
        bucket.list_blobs.side_effect = lambda prefix: current.values() if prefix == 'latest/' else []
        current['latest/manifest.json'].download_as_bytes.return_value = json.dumps({
            'format': 'sdow-packed-v3', 'source': {'date': '20261201'},
        }).encode()
        with mock.patch.object(publisher, 'copy_once') as copy:
            with self.assertRaisesRegex(ValueError, 'newer'):
                publisher.rotate(bucket, '20261201', {}, 'sdow-packed-v2')
        copy.assert_not_called()
        bucket.delete_blob.assert_not_called()

    def test_markerless_same_date_downgrade_is_not_a_resumable_upgrade(self):
        bucket = mock.Mock()
        current, archive = {}, {}
        prefix = 'archive/20261201/sdow-packed-v3/'
        for name in publisher.PACKED:
            old = mock.Mock(size=100, crc32c='old-' + name)
            old.name = prefix + name
            archive[old.name] = old
            latest = mock.Mock(generation=124, size=100, crc32c='old-' + name)
            latest.name = 'latest/' + name
            if name != 'SHA256SUMS':
                current[latest.name] = latest
        manifest = mock.Mock(size=100, crc32c='old-manifest')
        manifest.name = prefix + 'manifest.json'
        manifest.download_as_bytes.return_value = json.dumps({
            'format': 'sdow-packed-v3', 'source': {'date': '20261201'},
        }).encode()
        archive[manifest.name] = manifest
        checksum = mock.Mock()
        checksum.name = prefix + 'SHA256SUMS'
        archive[checksum.name] = checksum
        bucket.list_blobs.side_effect = lambda prefix: (current.values() if prefix == 'latest/'
                                                        else archive.values())
        files = {name: {'size': 200, 'crc32c': 'new-' + name} for name in publisher.PACKED}
        with self.assertRaisesRegex(ValueError, 'newer'):
            publisher.rotate(bucket, '20261201', files, 'sdow-packed-v2')

    def test_markerless_empty_latest_rejects_newer_completed_archive(self):
        bucket = mock.Mock()
        archive = {}
        prefix = 'archive/20270101/'
        for name in publisher.PACKED:
            obj = mock.Mock(size=100, crc32c='old-' + name)
            obj.name = prefix + name
            archive[obj.name] = obj
        manifest = mock.Mock()
        manifest.name = prefix + 'manifest.json'
        manifest.download_as_bytes.return_value = json.dumps({
            'format': 'sdow-packed-v3', 'source': {'date': '20270101'},
        }).encode()
        archive[manifest.name] = manifest
        bucket.list_blobs.side_effect = lambda prefix: [] if prefix == 'latest/' else archive.values()
        with self.assertRaisesRegex(ValueError, 'newer'):
            publisher.rotate(bucket, '20261201', {}, 'sdow-packed-v3')

    def test_markerless_target_only_rejects_archived_same_version(self):
        bucket = mock.Mock()
        current, archive = {}, {}
        archive_prefix = 'archive/20261201/sdow-packed-v3/'
        files = {name: {'size': 200, 'crc32c': 'new-' + name} for name in publisher.PACKED}
        for name in publisher.PACKED:
            archived = mock.Mock(size=100, crc32c='old-' + name)
            archived.name = archive_prefix + name
            archive[archived.name] = archived
            if name != 'SHA256SUMS':
                latest = mock.Mock(generation=124, size=files[name]['size'], crc32c=files[name]['crc32c'])
                latest.name = 'latest/' + name
                current[latest.name] = latest
        manifest = mock.Mock()
        manifest.name = archive_prefix + 'manifest.json'
        manifest.download_as_bytes.return_value = json.dumps({
            'format': 'sdow-packed-v3', 'source': {'date': '20261201'},
        }).encode()
        archive[manifest.name] = manifest
        bucket.list_blobs.side_effect = lambda prefix: (current.values() if prefix == 'latest/'
                                                        else archive.values())
        with self.assertRaisesRegex(ValueError, 'newer'):
            publisher.rotate(bucket, '20261201', files, 'sdow-packed-v3')

    def test_markerless_empty_latest_can_start_after_older_archive(self):
        bucket = mock.Mock()
        archive = {}
        prefix = 'archive/20261101/'
        for name in publisher.PACKED:
            obj = mock.Mock(size=100, crc32c='old-' + name)
            obj.name = prefix + name
            archive[obj.name] = obj
        manifest = mock.Mock()
        manifest.name = prefix + 'manifest.json'
        manifest.download_as_bytes.return_value = json.dumps({
            'format': 'sdow-packed-v3', 'source': {'date': '20261101'},
        }).encode()
        archive[manifest.name] = manifest
        checksum = mock.Mock()
        checksum.name = prefix + 'SHA256SUMS'
        archive[checksum.name] = checksum
        bucket.list_blobs.side_effect = lambda prefix: [] if prefix == 'latest/' else archive.values()
        self.assertEqual(publisher.rotate(bucket, '20261201', {}, 'sdow-packed-v3'), {})

    def test_remote_manifest_format_is_allowlisted_before_archive_path_use(self):
        archived = mock.Mock()
        archived.download_as_bytes.return_value = json.dumps({
            'format': '../../latest', 'source': {'date': '20261201'},
        }).encode()
        archive = {'archive/20261201/manifest.json': archived}
        with self.assertRaisesRegex(ValueError, 'Unsupported packed graph format'):
            publisher._archive_prefix(mock.Mock(), archive, '20261201', 'sdow-packed-v1')

    def test_publish_format_is_allowlisted(self):
        bucket = mock.Mock()
        with self.assertRaisesRegex(ValueError, 'Unsupported packed graph format'):
            publisher.rotate(bucket, '20261201', {}, '../../latest')
        bucket.reload.assert_not_called()

    def test_same_date_upgrade_uses_scoped_archive_if_flat_date_is_other_format(self):
        bucket = mock.Mock()
        current, archive = {}, {}
        for name in publisher.PACKED:
            obj = mock.Mock(generation=123)
            obj.name = 'latest/' + name
            current[obj.name] = obj
        flat_manifest = mock.Mock()
        flat_manifest.name = 'archive/20261201/manifest.json'
        flat_manifest.download_as_bytes.return_value = json.dumps({
            'format': 'sdow-packed-v3', 'source': {'date': '20261201'},
        }).encode()
        archive[flat_manifest.name] = flat_manifest
        bucket.list_blobs.side_effect = lambda prefix: (current.values() if prefix == 'latest/'
                                                        else archive.values())
        current['latest/manifest.json'].download_as_bytes.return_value = json.dumps({
            'format': 'sdow-packed-v1', 'source': {'date': '20261201'},
        }).encode()
        with mock.patch.object(publisher, 'copy_once') as copy:
            publisher.rotate(bucket, '20261201', {}, 'sdow-packed-v3')
        self.assertEqual([call.args[2] for call in copy.call_args_list], [
            'archive/20261201/sdow-packed-v1/' + name for name in publisher.PACKED
        ])

    def test_same_date_archive_conflict_keeps_latest_marker(self):
        bucket = mock.Mock()
        current = {}
        for name in publisher.PACKED:
            obj = mock.Mock(generation=123)
            obj.name = 'latest/' + name
            current[obj.name] = obj
        bucket.list_blobs.side_effect = lambda prefix: current.values() if prefix == 'latest/' else []
        current['latest/manifest.json'].download_as_bytes.return_value = json.dumps({
            'format': 'sdow-packed-v1', 'source': {'date': '20261201'},
        }).encode()
        with mock.patch.object(publisher, 'copy_once', side_effect=ValueError('conflicting archive')):
            with self.assertRaisesRegex(ValueError, 'conflicting archive'):
                publisher.rotate(bucket, '20261201', {}, 'sdow-packed-v3')
        bucket.delete_blob.assert_not_called()

    def test_markerless_same_date_upgrade_resumes_only_prior_or_target_files(self):
        bucket = mock.Mock()
        current, archive = {}, {}
        names = publisher.PACKED
        previous_prefix = 'archive/20261201/sdow-packed-v1/'
        for name in names:
            old = mock.Mock(size=100, crc32c='old-' + name)
            old.name = previous_prefix + name
            archive[old.name] = old
            value = ('new-' + name, 200) if name == 'graph.bin.gz' else ('old-' + name, 100)
            latest = mock.Mock(generation=124, size=value[1], crc32c=value[0])
            latest.name = 'latest/' + name
            if name != 'SHA256SUMS':
                current[latest.name] = latest
        manifest = mock.Mock()
        manifest.name = previous_prefix + 'manifest.json'
        manifest.size, manifest.crc32c = 100, 'old-manifest.json'
        manifest.download_as_bytes.return_value = json.dumps({
            'format': 'sdow-packed-v1', 'source': {'date': '20261201'},
        }).encode()
        archive[manifest.name] = manifest
        checksum = mock.Mock()
        checksum.name = previous_prefix + 'SHA256SUMS'
        archive[checksum.name] = checksum
        bucket.list_blobs.side_effect = lambda prefix: (current.values() if prefix == 'latest/'
                                                        else archive.values())
        files = {name: {'size': 200, 'crc32c': 'new-' + name} for name in names}
        with mock.patch.object(publisher, 'verify_copy') as verify:
            result = publisher.rotate(bucket, '20261201', files, 'sdow-packed-v3')
        self.assertEqual(result, current)
        verify.assert_called_once_with(files['graph.bin.gz'], current['latest/graph.bin.gz'], 'STANDARD')
        bucket.delete_blob.assert_not_called()

    def test_markerless_upgrade_refuses_unrelated_current_bytes(self):
        bucket = mock.Mock()
        current, archive = {}, {}
        prefix = 'archive/20261201/sdow-packed-v1/'
        for name in publisher.PACKED:
            old = mock.Mock(size=100, crc32c='old-' + name)
            old.name = prefix + name
            archive[old.name] = old
            latest = mock.Mock(generation=124, size=500, crc32c='unknown')
            latest.name = 'latest/' + name
            if name != 'SHA256SUMS':
                current[latest.name] = latest
        manifest = mock.Mock()
        manifest.name = prefix + 'manifest.json'
        manifest.size, manifest.crc32c = 100, 'old-manifest.json'
        manifest.download_as_bytes.return_value = json.dumps({
            'format': 'sdow-packed-v1', 'source': {'date': '20261201'},
        }).encode()
        archive[manifest.name] = manifest
        checksum = mock.Mock()
        checksum.name = prefix + 'SHA256SUMS'
        archive[checksum.name] = checksum
        bucket.list_blobs.side_effect = lambda prefix: (current.values() if prefix == 'latest/'
                                                        else archive.values())
        files = {name: {'size': 200, 'crc32c': 'new-' + name} for name in publisher.PACKED}
        with self.assertRaisesRegex(ValueError, 'neither the archived release nor this publish'):
            publisher.rotate(bucket, '20261201', files, 'sdow-packed-v3')

    def test_refuses_unknown_partial_upload(self):
        bucket = mock.Mock()
        obj = mock.Mock()
        obj.name = 'latest/graph.bin.gz'
        bucket.list_blobs.side_effect = lambda prefix: [obj] if prefix == 'latest/' else []
        with mock.patch.object(publisher, 'open_bucket', return_value=bucket):
            with self.assertRaisesRegex(ValueError, 'newer'):
                publisher.publish(self.root, 'example', 'billing')
        bucket.blob.assert_not_called()

    def test_refuses_unexpected_manifest_data(self):
        path = self.root / 'manifest.json'
        original = json.loads(path.read_bytes())
        for field in ('extra', 'format', 'sampled_edges_verified'):
            path.write_text(json.dumps({**original, field: {'private': 'value'}}))
            with self.assertRaises(ValueError):
                publisher.validate(self.root)

    def test_refuses_changed_dataset_and_uploads_nothing(self):
        date, _, metadata_hash, manifest = publisher.validate(self.root)
        with mock.patch.object(publisher, 'validate', return_value=(date, '0' * 64, metadata_hash, manifest)), \
             mock.patch.object(publisher, 'open_bucket') as run:
            with self.assertRaisesRegex(ValueError, 'changed while compressing'):
                publisher.publish(self.root, 'example', 'billing')
        run.assert_not_called()

    def test_stops_before_upload_if_disk_reserve_is_missing(self):
        with mock.patch.object(publisher.shutil, 'disk_usage', return_value=mock.Mock(free=0)), \
             mock.patch.object(publisher, 'open_bucket') as run:
            with self.assertRaisesRegex(OSError, 'Insufficient free disk'):
                publisher.publish(self.root, 'example', 'billing')
        run.assert_not_called()

    def test_refuses_metadata_containing_history(self):
        with contextlib.closing(sqlite3.connect(self.root / 'metadata.sqlite')) as db, db:
            db.execute('CREATE TABLE sqliteSearches(value TEXT)')
        with mock.patch.object(publisher, 'open_bucket') as run:
            with self.assertRaisesRegex(ValueError, 'unexpected tables'):
                publisher.publish(self.root, 'example', 'billing')
        run.assert_not_called()

    def test_refuses_mismatched_graph_before_upload(self):
        with contextlib.closing(sqlite3.connect(self.root / 'metadata.sqlite')) as db, db:
            db.execute("UPDATE packed_graph_info SET sha256='wrong'")
        with mock.patch.object(publisher, 'open_bucket') as run:
            with self.assertRaisesRegex(ValueError, 'do not match'):
                publisher.publish(self.root, 'example', 'billing')
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
