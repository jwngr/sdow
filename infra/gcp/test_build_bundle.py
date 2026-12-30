import os
import tempfile
import unittest
from pathlib import Path

from infra.gcp.build_bundle import build


class BundleTest(unittest.TestCase):
    def test_bundle_bytes_ignore_file_timestamps_and_output_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / 'worker'
            binary.write_bytes(b'\x7fELF\x02\x01' + bytes(12) + b'\x3e\x00')
            first, second = root / 'app-first.tar.gz', root / 'app-second.tar.gz'
            digest = build(first, worker=binary)
            os.utime(binary, (1, 1))
            self.assertEqual(build(second, worker=binary), digest)

    def test_rejects_non_linux_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / 'worker'
            binary.write_bytes(b'not a Linux binary')
            with self.assertRaisesRegex(ValueError, 'Linux x86-64'):
                build(root / 'invalid.tar.gz', worker=binary)


if __name__ == '__main__':
    unittest.main()
