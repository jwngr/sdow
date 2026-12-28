#!/usr/bin/env python3
"""Create the application artifact consumed by the GCP startup script."""
import argparse
import hashlib
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKER = 'rust-search'
BACKEND = ('__init__.py', 'database.py', 'helpers.py',
           'rust_search.py', 'packed_graph.py', 'process_memory.py', 'logging_utils.py', 'server.py')
DEPLOY = ('activate_https.sh', 'backup_history.py', 'health_check.py',
          'install_tls.sh', 'scheduled_backup.py', 'nginx-http.conf', 'nginx-https.conf', 'renew_cert.sh')


def entries(root):
    entries = [(root / 'sdow' / name, 'sdow/' + name) for name in BACKEND]
    entries += [(root / 'infra/gcp' / name, 'deploy/' + name) for name in DEPLOY]
    entries += [(root / 'infra/gcp/requirements.lock', 'requirements.lock'),
                (root / 'sdow/rust/search.rs', 'rust_search.rs'),
                (root / 'sql/createSearchesTable.sql', 'createSearchesTable.sql')]
    return entries


def build(destination, root=ROOT, worker=None):
    files = entries(root)
    if worker is not None:
        with worker.open('rb') as stream:
            header = stream.read(20)
        if header[:6] != b'\x7fELF\x02\x01' or header[18:20] != b'\x3e\x00':
            raise ValueError('Expected a Linux x86-64 Rust worker')
        files = [(source, name) for source, name in files if name != 'rust_search.rs']
        files.append((worker, WORKER))
    with tarfile.open(destination, 'x:gz') as archive:
        for source, name in files:
            if not source.is_file():
                raise FileNotFoundError(source)
            info = archive.gettarinfo(str(source), arcname=name)
            info.uid = info.gid = 0
            info.uname = info.gname = ''
            info.mode = 0o755 if name == WORKER or source.suffix == '.sh' else 0o644
            with source.open('rb') as stream:
                archive.addfile(info, stream)
    with destination.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='new app.tar.gz file')
    parser.add_argument('--worker', type=Path, help='Prebuilt Linux x86-64 worker for a compiler-free bundle')
    args = parser.parse_args()
    print(build(args.output, worker=args.worker))


if __name__ == '__main__':
    main()
