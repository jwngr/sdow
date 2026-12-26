import gzip
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from infra.gcp import download_artifacts as artifacts


class DownloadArtifactsTest(unittest.TestCase):
    def test_artifact_prefix_validation(self):
        self.assertEqual(artifacts.artifact_object('', 'app.tar.gz'), 'app.tar.gz')
        self.assertEqual(artifacts.artifact_object('20261201/release-1', 'app.tar.gz'),
                         '20261201/release-1/app.tar.gz')
        for prefix in ('../escape', '/absolute', 'a//b', 'a/', "a'bad"):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                artifacts.artifact_object(prefix, 'app.tar.gz')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.destination = Path(self.tmp.name) / 'graph.bin'
        self.destination.write_bytes(b'previous verified file')
        self.data = (b'graph test data' * 10000)
        self.digest = hashlib.sha256(self.data).hexdigest()

    def download(self, payload, digest=None, compressed=True, reserve=0):
        with mock.patch.object(artifacts.urllib.request, 'urlopen', return_value=io.BytesIO(payload)) as fetch:
            artifacts.download('https://example.invalid/artifact', self.destination,
                               digest or self.digest, 'token', compressed=compressed, reserve=reserve)
        self.assertEqual(fetch.call_args.args[0].get_header('Accept-encoding'), 'identity')

    def test_streams_gzip_and_replaces_only_after_verification(self):
        self.download(gzip.compress(self.data))
        self.assertEqual(self.destination.read_bytes(), self.data)
        self.assertFalse(self.destination.with_name('graph.bin.partial').exists())

    def test_accepts_uncompressed_application_artifact(self):
        self.download(self.data, compressed=False)
        self.assertEqual(self.destination.read_bytes(), self.data)

    def test_corruption_or_wrong_hash_preserves_previous_file(self):
        for payload, digest in ((gzip.compress(self.data)[:-4], self.digest),
                                (gzip.compress(self.data), '0' * 64)):
            with self.subTest(digest=digest), self.assertRaises((ValueError, EOFError, OSError)):
                self.download(payload, digest=digest)
            self.assertEqual(self.destination.read_bytes(), b'previous verified file')
            self.assertFalse(self.destination.with_name('graph.bin.partial').exists())

    def test_insufficient_space_preserves_previous_file(self):
        with mock.patch.object(artifacts.shutil, 'disk_usage', return_value=shutil_usage(100)), \
             self.assertRaisesRegex(OSError, 'Insufficient free disk'):
            self.download(gzip.compress(self.data), reserve=100)
        self.assertEqual(self.destination.read_bytes(), b'previous verified file')
        self.assertFalse(self.destination.with_name('graph.bin.partial').exists())


def shutil_usage(free):
    from collections import namedtuple
    return namedtuple('usage', 'total used free')(1000, 1000 - free, free)


if __name__ == '__main__':
    unittest.main()
