#!/usr/bin/env python3
"""Create the application artifact consumed by the GCP startup script."""
import argparse
import io
import hashlib
import struct
import tarfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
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


def write_gzip(source, output):
    """Write a gzip member with fixed stored-block boundaries."""
    # The gzip header specifies DEFLATE, zero mtime, and an unspecified OS.
    output.write(bytes.fromhex('1f8b08000000000000ff'))
    crc = size = 0
    while block := source.read(65_535):
        length = len(block)
        output.write(struct.pack('<BHH', 0, length, length ^ 0xffff))
        output.write(block)
        crc = zlib.crc32(block, crc)
        size += length
    # An empty final stored block terminates any number of full data blocks.
    output.write(struct.pack('<BHHII', 1, 0, 0xffff, crc, size % 2**32))


def build(destination, root=ROOT):
    with destination.open('xb') as output, io.BytesIO() as payload:
        with tarfile.open(fileobj=payload, mode='w') as archive:
            for source, name in entries(root):
                if not source.is_file():
                    raise FileNotFoundError(source)
                info = tarfile.TarInfo(name)
                info.size = source.stat().st_size
                info.mode = 0o755 if source.suffix == '.sh' else 0o644
                with source.open('rb') as stream:
                    archive.addfile(info, stream)
        payload.seek(0)
        write_gzip(payload, output)
    with destination.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='new app.tar.gz file')
    args = parser.parse_args()
    print(build(args.output))


if __name__ == '__main__':
    main()
