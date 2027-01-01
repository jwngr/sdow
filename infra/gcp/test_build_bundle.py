import hashlib
import os
import tarfile
import tempfile
import unittest
from pathlib import Path

from infra.gcp.build_bundle import build


class BundleTest(unittest.TestCase):
    def test_locked_versions_match_direct_requirements(self):
        root = Path(__file__).resolve().parents[2]
        direct = dict(line.replace(' ', '').split('==') for line in
                      (root / 'requirements.txt').read_text().splitlines() if line.strip())
        locked = dict(line.split('==', 1)[0:2] for line in
                      (root / 'infra/gcp/requirements.lock').read_text().splitlines()
                      if line and not line[0].isspace() and '==' in line)
        for name, version in direct.items():
            with self.subTest(name=name):
                self.assertEqual(locked[name].split()[0], version)

    def test_bundle_contains_only_the_application_and_deploy_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'app.tar.gz'
            binary = root / 'worker'
            binary.write_bytes(b'\x7fELF\x02\x01' + bytes(12) + b'\x3e\x00')
            digest = build(path, worker=binary)
            self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest())
            with tarfile.open(path) as archive:
                names = set(archive.getnames())
                self.assertIn('sdow/server.py', names)
                self.assertIn('sdow/title_hash.py', names)
                self.assertIn('sdow/logging_utils.py', names)
                self.assertIn('sdow/rust_search.py', names)
                self.assertIn('requirements.lock', names)
                self.assertEqual(archive.extractfile('requirements.lock').read(),
                                 (Path(__file__).resolve().parents[2] / 'infra/gcp/requirements.lock').read_bytes())
                self.assertNotIn('sdow/breadth_first_search.py', names)
                self.assertNotIn('rust_search.rs', names)
                self.assertEqual(archive.getmember('rust-search').mode, 0o755)
                self.assertEqual(archive.extractfile('rust-search').read(), binary.read_bytes())
                self.assertIn('deploy/nginx-https.conf', names)
                self.assertIn('deploy/backup_history.py', names)
                self.assertIn('deploy/scheduled_backup.py', names)
                self.assertFalse(any(name.endswith('.sqlite') for name in names))
                self.assertTrue(all(not member.name.startswith('/') and '..' not in Path(member.name).parts
                                    for member in archive.getmembers()))
            with self.assertRaises(FileExistsError):
                build(path, worker=binary)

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
