import hashlib
import tarfile
import tempfile
import unittest
from pathlib import Path

from infra.gcp.build_bundle import build


class BundleTest(unittest.TestCase):
    def test_bundle_contains_only_the_application_and_deploy_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'app.tar.gz'
            digest = build(path)
            self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest())
            with tarfile.open(path) as archive:
                names = set(archive.getnames())
                self.assertIn('sdow/server.py', names)
                self.assertIn('sdow/rust_search.py', names)
                self.assertIn('requirements.txt', names)
                self.assertEqual(archive.extractfile('requirements.txt').read(),
                                 (Path(__file__).resolve().parents[2] / 'requirements.txt').read_bytes())
                self.assertNotIn('sdow/breadth_first_search.py', names)
                self.assertIn('rust_search.rs', names)
                self.assertIn('deploy/nginx-https.conf', names)
                self.assertIn('deploy/backup_history.py', names)
                self.assertFalse(any(name.endswith('.sqlite') for name in names))
                self.assertTrue(all(not member.name.startswith('/') and '..' not in Path(member.name).parts
                                    for member in archive.getmembers()))
            with self.assertRaises(FileExistsError):
                build(path)


if __name__ == '__main__':
    unittest.main()
