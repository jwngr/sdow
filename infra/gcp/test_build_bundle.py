import hashlib
import os
import tarfile
import tempfile
import unittest
from pathlib import Path

from infra.gcp.build_bundle import build, entries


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

    def test_bundle_bytes_ignore_file_and_archive_timestamps(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for source, name in entries(root):
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text(name if name != 'requirements.lock' else 'x' * 65_536)
                os.utime(source, (12, 12))
            first, second = root / 'first.tar.gz', root / 'second.tar.gz'
            digest = build(first, root)
            for source, _ in entries(root):
                os.utime(source, (34, 34))
            self.assertEqual(build(second, root), digest)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            with tarfile.open(first) as archive:
                self.assertTrue(all(member.mtime == 0 for member in archive.getmembers()))
            bundle = first.read_bytes()
            self.assertEqual(bundle[4:8], bytes(4))
            self.assertEqual(bundle[10:15], bytes.fromhex('00ffff0000'))
            self.assertEqual(bundle[-13:-8], bytes.fromhex('010000ffff'))

    def test_bundle_contains_only_the_application_and_deploy_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'app.tar.gz'
            digest = build(path)
            self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest())
            with tarfile.open(path) as archive:
                names = set(archive.getnames())
                self.assertIn('sdow/server.py', names)
                self.assertIn('sdow/logging_utils.py', names)
                self.assertIn('sdow/rust_search.py', names)
                self.assertIn('requirements.lock', names)
                self.assertEqual(archive.extractfile('requirements.lock').read(),
                                 (Path(__file__).resolve().parents[2] / 'infra/gcp/requirements.lock').read_bytes())
                self.assertNotIn('sdow/breadth_first_search.py', names)
                self.assertIn('rust_search.rs', names)
                self.assertIn('deploy/nginx-https.conf', names)
                self.assertIn('deploy/backup_history.py', names)
                self.assertIn('deploy/scheduled_backup.py', names)
                self.assertFalse(any(name.endswith('.sqlite') for name in names))
                self.assertTrue(all(not member.name.startswith('/') and '..' not in Path(member.name).parts
                                    for member in archive.getmembers()))
            with self.assertRaises(FileExistsError):
                build(path)


if __name__ == '__main__':
    unittest.main()
