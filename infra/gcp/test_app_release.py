import hashlib
import io
import json
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from infra.gcp import app_release as app
from infra.gcp.build_bundle import build


class PreparationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bundle = self.root / 'app.tar.gz'
        # Simulate an already-retained source-only archive without a second packager.
        with tarfile.open(self.bundle, 'x:gz') as archive:
            root = Path(__file__).resolve().parents[2]
            for name, source in [('sdow/server.py', 'sdow/server.py'),
                                 ('rust_search.rs', 'sdow/rust/search.rs'),
                                 ('deploy/nginx-http.conf', 'infra/gcp/nginx-http.conf')]:
                archive.add(root / source, arcname=name)
        self.digest = hashlib.sha256(self.bundle.read_bytes()).hexdigest()
        self.uri = 'gs://example/apps/test/app.tar.gz'
        self.enterContext(mock.patch.object(app, 'ROOT', self.root))
        self.enterContext(mock.patch.object(app, 'LOCK', self.root / 'lock'))
        self.sync = self.enterContext(mock.patch.object(app, 'sync_release'))
        self.real_fetch = app.fetch
        self.real_build = app.build
        self.fetch = self.enterContext(mock.patch.object(app, 'fetch', side_effect=self.copy))
        self.build = self.enterContext(mock.patch.object(app, 'build', side_effect=self.compile))

    def copy(self, uri, digest, destination):
        data = self.bundle.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), digest)
        destination.write_bytes(data)

    def compile(self, root):
        for name in ('venv/bin/gunicorn', 'rust-search'):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(mode=0o755)

    def test_retry_and_reuse(self):
        self.build.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            app.prepare(self.uri, self.digest)
        self.build.side_effect = self.compile
        path = app.prepare(self.uri, self.digest)
        self.assertFalse((path / 'deploy').exists())
        self.assertEqual(path, app.prepare(self.uri, self.digest))
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(self.build.call_count, 2)

    def test_retry_reclaims_unfinished_build_before_disk_check(self):
        release = self.root / 'releases' / self.digest
        leftover = release / 'leftover-build-output'
        retired = release.with_suffix('.retired')
        self.build.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            app.prepare(self.uri, self.digest)
        leftover.touch()

        def disk_usage(_):
            reserve = app.MIN_FREE_BYTES + 1024**3
            unreclaimed = leftover.exists() or (retired / 'interrupted' / leftover.name).exists()
            return mock.Mock(free=reserve - 1 if unreclaimed else reserve)

        self.build.side_effect = self.compile
        with mock.patch.object(app.shutil, 'disk_usage', side_effect=disk_usage):
            self.assertEqual(app.prepare(self.uri, self.digest), release)
        self.assertTrue((release / 'release.json').is_file())
        self.assertFalse(leftover.exists())

    def test_interruption_before_retry_marker_is_written_allows_retry(self):
        with mock.patch.object(Path, 'write_text', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                app.prepare(self.uri, self.digest)
        self.assertFalse((self.root / 'releases' / self.digest).exists())
        self.assertTrue((app.prepare(self.uri, self.digest) / 'release.json').is_file())

    def test_interrupted_retirement_is_reclaimed_before_disk_check(self):
        release = self.root / 'releases' / self.digest
        retired = release.with_suffix('.retired')
        rmtree = app.shutil.rmtree

        for remove_marker in (False, True):
            with self.subTest(remove_marker=remove_marker):
                self.build.side_effect = RuntimeError
                with self.assertRaises(RuntimeError):
                    app.prepare(self.uri, self.digest)

                def interrupt(path, **kwargs):
                    if Path(path).name == 'interrupted':
                        if remove_marker:
                            (Path(path) / '.building').unlink()
                        os._exit(86)
                    return rmtree(path, **kwargs)

                # Exit without running TemporaryDirectory cleanup.
                pid = os.fork()
                if pid == 0:
                    try:
                        with mock.patch.object(app.shutil, 'rmtree', side_effect=interrupt):
                            app.prepare(self.uri, self.digest)
                    finally:
                        os._exit(1)
                _, status = os.waitpid(pid, 0)
                self.assertEqual(os.waitstatus_to_exitcode(status), 86)
                self.assertFalse(release.exists())
                self.assertTrue((retired / 'interrupted' / 'sdow/server.py').is_file())

                def disk_usage(_):
                    self.assertFalse(retired.exists())
                    return mock.Mock(free=app.MIN_FREE_BYTES + 1024**3)

                self.build.side_effect = self.compile
                with mock.patch.object(app.shutil, 'disk_usage', side_effect=disk_usage):
                    self.assertTrue((app.prepare(self.uri, self.digest) / 'release.json').is_file())
                rmtree(release)

    def test_unrecognized_retirement_is_preserved(self):
        retired = self.root / 'releases' / (self.digest + '.retired')
        retired.mkdir(parents=True)
        sentinel = retired / 'other'
        sentinel.touch()
        with self.assertRaisesRegex(ValueError, 'unknown retirement'):
            app.prepare(self.uri, self.digest)
        self.assertTrue(sentinel.exists())
        self.fetch.assert_not_called()

    def test_reuse_repairs_uri_only_after_verifying_new_copy(self):
        marker = app.prepare(self.uri, self.digest) / 'release.json'
        replacement = 'gs://example/other/app.tar.gz'
        with mock.patch.object(app, 'fetch', side_effect=ValueError):
            with self.assertRaises(ValueError):
                app.prepare(replacement, self.digest)
        self.assertEqual(json.loads(marker.read_text())['uri'], self.uri)
        app.prepare(replacement, self.digest)
        self.assertEqual(json.loads(marker.read_text())['uri'], replacement)
        self.assertEqual(self.build.call_count, 1)

    def test_sync_failure_never_activates_an_unflushed_release(self):
        release = self.root / 'releases' / self.digest
        self.sync.side_effect = [None, None, OSError('flush failed')]
        with self.assertRaisesRegex(OSError, 'flush failed'):
            app.prepare(self.uri, self.digest)
        self.assertTrue((release / '.building').is_file())
        self.assertFalse((release / 'release.json').exists())
        self.sync.side_effect = None
        self.assertEqual(app.prepare(self.uri, self.digest), release)

    def test_reuse_requires_a_successful_flush(self):
        app.prepare(self.uri, self.digest)
        self.sync.side_effect = OSError('flush failed')
        with self.assertRaisesRegex(OSError, 'flush failed'):
            app.prepare(self.uri, self.digest)

    def test_preflight(self):
        with app.exclusive(), self.assertRaises(BlockingIOError), app.exclusive():
            self.fail()
        with self.assertRaises(ValueError):
            app.prepare(self.uri, '../escape')
        with mock.patch.object(app.shutil, 'disk_usage', return_value=mock.Mock(free=0)):
            with self.assertRaises(OSError):
                app.prepare(self.uri, self.digest)
        self.fetch.assert_not_called()

    def test_reject_unexpected_members(self):
        for name, kind in [('../escape', tarfile.REGTYPE), ('sdow/server.py', tarfile.SYMTYPE),
                           ('data/graph.bin', tarfile.REGTYPE)]:
            with self.subTest(name=name):
                with tarfile.open(self.bundle, 'w:gz') as archive:
                    member = tarfile.TarInfo(name)
                    member.type = kind
                    archive.addfile(member, io.BytesIO())
                with self.assertRaises(ValueError):
                    app.unpack(self.bundle, self.root)

    def test_unknown_directory_preserved(self):
        release = app.prepare(self.uri, self.digest)
        (release / 'release.json').unlink()
        with self.assertRaises(ValueError):
            app.prepare(self.uri, self.digest)
        self.assertTrue((release / 'rust-search').exists())

    def test_incomplete_build_never_published(self):
        self.build.side_effect = None
        with self.assertRaises(ValueError):
            app.prepare(self.uri, self.digest)
        self.assertFalse((self.root / 'releases' / self.digest / 'release.json').exists())

    def test_prebuilt_worker_is_installed_without_a_compiler(self):
        binary = self.root / 'worker'
        binary.write_bytes(b'\x7fELF\x02\x01' + bytes(12) + b'\x3e\x00')
        self.bundle.unlink()
        self.digest = build(self.bundle, worker=binary)
        with mock.patch.object(app, 'build', self.real_build), \
                mock.patch.object(app.subprocess, 'run') as run:
            def install(args, *, cwd, **kwargs):
                if args[:2] == ('venv/bin/pip', '--disable-pip-version-check'):
                    gunicorn = cwd / 'venv/bin/gunicorn'
                    gunicorn.parent.mkdir(parents=True)
                    gunicorn.touch(mode=0o755)

            run.side_effect = install
            path = app.prepare(self.uri, self.digest)
        worker = path / 'rust-search'
        self.assertEqual(worker.read_bytes(), binary.read_bytes())
        self.assertTrue(os.access(worker, os.X_OK))
        self.assertFalse((path / 'rust_search.rs').exists())
        self.assertEqual([call.args[0][0] for call in run.call_args_list],
                         ['python3', 'venv/bin/pip', 'venv/bin/python', 'python3'])

    def test_bad_checksum_never_published(self):
        responses = [io.BytesIO(b'{"access_token":"test"}'), io.BytesIO(b'wrong')]
        with mock.patch.object(app.urllib.request, 'urlopen', side_effect=responses):
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                self.real_fetch(self.uri, self.digest, self.root / 'bad')
        self.assertFalse((self.root / 'bad').exists())
