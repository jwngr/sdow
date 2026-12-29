#!/usr/bin/env python3
"""Package the CI-built backend worker and application files."""
import argparse
import gzip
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


def build(destination, worker, root=ROOT):
    with worker.open('rb') as stream:
        header = stream.read(20)
    if header[:6] != b'\x7fELF\x02\x01' or header[18:20] != b'\x3e\x00':
        raise ValueError('Expected a Linux x86-64 Rust worker')

    # Keep the matching source in the single CI bundle while the pinned
    # bootstrap script still compiles it on a fresh VM. Managed releases
    # use the binary directly.
    files = entries(root) + [(worker, WORKER)]
    with (destination.open('xb') as output,
          gzip.GzipFile(filename='', mode='wb', fileobj=output, mtime=0) as compressed,
          tarfile.open(fileobj=compressed, mode='w') as archive):
        for source, name in files:
            info = tarfile.TarInfo(name)
            info.size = source.stat().st_size
            info.mode = 0o755 if name == WORKER or source.suffix == '.sh' else 0o644
            with source.open('rb') as stream:
                archive.addfile(info, stream)
    with destination.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='new app.tar.gz file')
    parser.add_argument('--worker', type=Path, required=True, help='Prebuilt Linux x86-64 worker')
    args = parser.parse_args()
    print(build(args.output, worker=args.worker))


if __name__ == '__main__':
    main()
