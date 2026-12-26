#!/usr/bin/env python3
"""Publish a validated English Wikipedia dataset as public, immutable files."""
import argparse
import contextlib
import datetime
import hashlib
import gzip
import shutil
import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sdow.packed_graph import PackedGraph

TABLES = {
    'pages': ['id', 'title', 'is_redirect'],
    'redirects': ['source_id', 'target_id'],
    'packed_dataset_info': ['wiki'],
    'packed_graph_info': ['nodes', 'edges', 'sha256'],
}


def sha256(path):
    with path.open('rb') as src:
        return hashlib.file_digest(src, 'sha256').hexdigest()


def validate(dataset):
    dataset = Path(dataset)
    graph_path, metadata = dataset / 'graph.bin', dataset / 'metadata.sqlite'
    manifest = json.loads((dataset / 'manifest.json').read_text())
    source = manifest['source']
    date = source['date']
    if source['wiki'] != 'enwiki' or len(date) != 8 or not date.isascii() or not date.isdigit():
        raise ValueError('Expected an English Wikipedia dataset with a YYYYMMDD dump date')
    datetime.datetime.strptime(date, '%Y%m%d')
    graph = PackedGraph(graph_path)
    try:
        digest = sha256(graph_path)
        with contextlib.closing(sqlite3.connect(metadata.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if tables != set(TABLES):
                raise ValueError('Metadata contains unexpected tables; refusing public upload')
            for table, columns in TABLES.items():
                if [r[1] for r in db.execute(f'PRAGMA table_info({table})')] != columns:
                    raise ValueError(f'Unexpected columns in {table}')
            if db.execute('SELECT wiki FROM packed_dataset_info').fetchall() != [('enwiki',)]:
                raise ValueError('Metadata wiki does not match')
            if db.execute('SELECT nodes, edges, sha256 FROM packed_graph_info').fetchall() != [(graph.nodes, graph.edges, digest)]:
                raise ValueError('Graph and metadata do not match')
        if (manifest['graph_sha256'], manifest['nodes_in_id_range'], manifest['edges']) != (digest, graph.nodes, graph.edges):
            raise ValueError('Manifest and graph do not match')
        return date, digest, sha256(metadata)
    finally:
        graph.close()


def publish(dataset, bucket, billing_project, acl_mode='uniform'):
    if acl_mode not in ('private', 'uniform'):
        raise ValueError('Unsupported ACL mode')
    date, graph_hash, metadata_hash = validate(dataset)
    destination = f'gs://{bucket}/dumps/{date}/'
    with tempfile.TemporaryDirectory() as tmp:
        sums = Path(tmp) / 'SHA256SUMS'
        sums.write_text(f'{graph_hash}  graph.bin\n{metadata_hash}  metadata.sqlite\n')
        # Stream compression through bounded buffers; the archive contains no history.
        archives = []
        for name, expected in (('graph.bin', graph_hash), ('metadata.sqlite', metadata_hash)):
            path = Path(tmp) / (name + '.gz')
            digest = hashlib.sha256()
            with (Path(dataset) / name).open('rb') as src, path.open('wb') as raw:
                with gzip.GzipFile(filename='', mode='wb', compresslevel=6, fileobj=raw, mtime=0) as out:
                    while chunk := src.read(4 * 1024 * 1024):
                        if shutil.disk_usage(tmp).free < 2 * 1024**3 + len(chunk):
                            raise OSError('Insufficient free disk space for compressed dataset and reserve')
                        digest.update(chunk)
                        out.write(chunk)
            if digest.hexdigest() != expected:
                raise ValueError('Dataset changed while compressing: ' + name)
            archives.append(path)
        # Checksums describe the decompressed files and are published last.
        for path in (*archives, Path(dataset)/'manifest.json', sums):
            command = ['gcloud', 'storage', 'cp', '--billing-project='+billing_project,
                       '--if-generation-match=0']
            if acl_mode == 'private':
                command.append('--predefined-acl=publicRead')
            subprocess.run([*command, str(path), destination], check=True)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--bucket', default='sdow-prod-datasets')
    parser.add_argument('--billing-project', required=True)
    parser.add_argument('--acl-mode', choices=('private', 'uniform'), default='uniform',
                        help='use private for a legacy fine-grained bucket, uniform for bucket IAM')
    args = parser.parse_args()
    print(publish(args.dataset, args.bucket, args.billing_project, args.acl_mode))


if __name__ == '__main__':
    main()
