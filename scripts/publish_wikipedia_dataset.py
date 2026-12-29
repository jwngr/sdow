#!/usr/bin/env python3
"""Publish a public dataset to the current and dated archive locations."""
import argparse
import contextlib
import base64
import hashlib
import gzip
import shutil
import json
import sqlite3
import re
import sys
import tempfile
from pathlib import Path

import google_crc32c

from dataset_storage import PACKED, check_date, copy_once, inventory, open_bucket, verify_copy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sdow.packed_graph import PackedGraph
from sdow.title_hash import require_title_index

TABLES = {
    'pages': ['id', 'title', 'is_redirect'],
    'redirects': ['source_id', 'target_id'],
    'packed_dataset_info': ['wiki'],
    'packed_graph_info': ['nodes', 'edges', 'sha256'],
}
GRAPH_FORMATS = ('sdow-packed-v1', 'sdow-packed-v2', 'sdow-packed-v3')


def sha256(path):
    with path.open('rb') as src:
        return hashlib.file_digest(src, 'sha256').hexdigest()


def validate(dataset):
    dataset = Path(dataset)
    graph_path, metadata = dataset / 'graph.bin', dataset / 'metadata.sqlite'
    manifest = json.loads((dataset / 'manifest.json').read_bytes())
    if set(manifest) - {'format', 'source', 'graph_sha256', 'nodes_in_id_range', 'edges', 'sampled_edges_verified'}:
        raise ValueError('Unexpected public manifest fields')
    source = manifest['source']
    date = source['date']
    if source['wiki'] != 'enwiki' or set(source) - {'wiki', 'date', 'format', 'sha1'}:
        raise ValueError('Expected an English Wikipedia dataset with a YYYYMMDD dump date')
    check_date(date)
    if source.get('format', 'sdow-dump-v1') != 'sdow-dump-v1':
        raise ValueError('Unexpected public manifest format')
    for field in ('nodes_in_id_range', 'edges', 'sampled_edges_verified'):
        count = manifest.get(field, 0)
        if type(count) is not int or count < 0:
            raise ValueError('Invalid manifest count')
    for key, value in source.get('sha1', {}).items():
        if key not in ('page', 'redirect', 'linktarget', 'pagelinks') or not re.fullmatch('[a-f0-9]{40}', value):
            raise ValueError('Unexpected public source checksum')
    if (dataset / 'metadata.sqlite-wal').exists():
        raise ValueError('Close and checkpoint metadata before publishing')
    graph = PackedGraph(graph_path)
    try:
        if manifest.get('format', 'sdow-packed-v1') != graph.format:
            raise ValueError('Manifest format and graph do not match')
        digest = sha256(graph_path)
        with contextlib.closing(sqlite3.connect(metadata.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'")}
            expected = TABLES.copy()
            if 'redirects' not in tables:
                expected['pages'] = [*TABLES['pages'], 'target_id']
                del expected['redirects']
                require_title_index(db)
            if 'unicode_title_keys' in tables:
                expected['unicode_title_keys'] = ['title_key', 'page_id']
            if 'packed_source_info' in tables:
                expected['packed_source_info'] = ['dump_date']
            if tables != set(expected):
                raise ValueError('Metadata contains unexpected tables; refusing public upload')
            for table, columns in expected.items():
                if [r[1] for r in db.execute(f'PRAGMA table_info({table})')] != columns:
                    raise ValueError(f'Unexpected columns in {table}')
            if db.execute('SELECT wiki FROM packed_dataset_info').fetchall() != [('enwiki',)]:
                raise ValueError('Metadata wiki does not match')
            if 'packed_source_info' in tables and db.execute('SELECT dump_date FROM packed_source_info').fetchall() != [(date,)]:
                raise ValueError('Metadata dump date does not match manifest')
            if db.execute('SELECT nodes, edges, sha256 FROM packed_graph_info').fetchall() != [(graph.nodes, graph.edges, digest)]:
                raise ValueError('Graph and metadata do not match')
        if (manifest['graph_sha256'], manifest['nodes_in_id_range'], manifest['edges']) != (digest, graph.nodes, graph.edges):
            raise ValueError('Manifest and graph do not match')
        return date, digest, sha256(metadata), (json.dumps(manifest, indent=2, sort_keys=True) + '\n').encode()
    finally:
        graph.close()


def fingerprint(path):
    checksum = google_crc32c.Checksum()
    with path.open('rb') as src:
        for chunk in iter(lambda: src.read(4 * 1024**2), b''):
            checksum.update(chunk)
    return dict(size=path.stat().st_size, crc32c=base64.b64encode(checksum.digest()).decode())


def _release_info(obj):
    manifest = json.loads(obj.download_as_bytes())
    release_date = check_date(manifest['source']['date'])
    graph_format = manifest.get('format', 'sdow-packed-v1')
    if graph_format not in GRAPH_FORMATS:
        raise ValueError('Unsupported packed graph format in manifest')
    return release_date, graph_format


def _archive_prefix(bucket, archive, date, graph_format):
    """Keep the historical date-only path when it is empty or already this release."""
    flat = f'archive/{date}/'
    flat_objects = {key: obj for key, obj in archive.items() if key.startswith(flat)}
    if not flat_objects:
        return flat
    archived_manifest = flat_objects.get(flat + 'manifest.json')
    if archived_manifest is None and any(flat + name in flat_objects for name in PACKED):
        # Resume a partial flat archive; copy_once rejects conflicting content.
        return flat
    if archived_manifest is not None:
        archived_date, archived_format = _release_info(archived_manifest)
        if archived_date == date and archived_format == graph_format:
            return flat
    return f'archive/{date}/{graph_format}/'


def _completed_archives(archive):
    """Return completed archive releases as (date, format, prefix) tuples."""
    releases = []
    for key, obj in archive.items():
        if not key.endswith('/SHA256SUMS'):
            continue
        prefix = key[:-len('SHA256SUMS')]
        manifest = archive.get(prefix + 'manifest.json')
        if manifest is None:
            raise ValueError('Incomplete archived dataset')
        date, graph_format = _release_info(manifest)
        releases.append((date, graph_format, prefix))
    return releases


def _assert_after_archives(releases, date, graph_format, allow_same=False):
    target_version = GRAPH_FORMATS.index(graph_format)
    for release_date, archived_format, _ in releases:
        if (release_date > date or
                (release_date == date and (GRAPH_FORMATS.index(archived_format) > target_version or
                 (not allow_same and archived_format == graph_format)))):
            raise ValueError('Publish a newer dataset')


def rotate(bucket, date, files, graph_format='sdow-packed-v1'):
    if graph_format not in GRAPH_FORMATS:
        raise ValueError('Unsupported packed graph format for publish')
    bucket.reload()
    if not bucket.iam_configuration.uniform_bucket_level_access_enabled:
        raise ValueError('Expected uniform bucket-level access')
    current = inventory(bucket, 'latest/')
    if current.keys() - {'latest/' + name for name in PACKED}:
        raise ValueError('Unexpected files under latest/')
    marker = current.get('latest/SHA256SUMS')
    if marker is not None:
        if len(current) != len(PACKED):
            raise ValueError('Incomplete published dataset')
        previous, previous_format = _release_info(current['latest/manifest.json'])
        if previous == date and previous_format == graph_format:
            if set(files) != set(PACKED) or any(
                    files[name]['size'] != current['latest/' + name].size or
                    files[name]['crc32c'] != current['latest/' + name].crc32c
                    for name in PACKED):
                raise ValueError('Publish a newer dataset')
            archive = inventory(bucket, 'archive/')
            _assert_after_archives(_completed_archives(archive), date, graph_format, allow_same=True)
            for name in PACKED:
                verify_copy(files[name], current['latest/' + name], 'STANDARD')
            return current
        if previous > date or (previous == date and
                               GRAPH_FORMATS.index(previous_format) >= GRAPH_FORMATS.index(graph_format)):
            raise ValueError('Publish a newer dataset')
        archive = inventory(bucket, 'archive/')
        _assert_after_archives(_completed_archives(archive), date, graph_format)
        prefix = _archive_prefix(bucket, archive, previous, previous_format)
        for name in PACKED:
            copy_once(bucket, current['latest/' + name], prefix + name, 'COLDLINE')
        # A missing checksum file tells readers to retry during the short switch.
        bucket.delete_blob(marker.name, if_generation_match=marker.generation)
        del current[marker.name]
    else:
        archive = inventory(bucket, 'archive/')
        releases = _completed_archives(archive)
        _assert_after_archives(releases, date, graph_format)
        if not current:
            return current
        if all(key.split('/')[1] in files and
               files[key.split('/')[1]]['size'] == obj.size and
               files[key.split('/')[1]]['crc32c'] == obj.crc32c
               for key, obj in current.items()):
            for key, obj in current.items():
                name = key.split('/')[1]
                verify_copy(files[name], obj, 'STANDARD')
            return current
        # A retry may see a mix of the last archived release and this build.
        prior = [release for release in releases
                 if release[0] < date or (release[0] == date and
                                          GRAPH_FORMATS.index(release[1]) < GRAPH_FORMATS.index(graph_format))]
        if not prior:
            # A markerless latest/ with no completed prior archive is not a resumable switch.
            raise ValueError('Publish a newer dataset')
        resumed = False
        for previous, previous_format, prefix in sorted(prior, reverse=True):
            archived_files = {name: archive.get(prefix + name) for name in PACKED}
            if any(obj is None for obj in archived_files.values()):
                continue
            matches = True
            for key, obj in current.items():
                name = key.split('/')[1]
                old = archived_files[name]
                is_prior = old.crc32c == obj.crc32c and old.size == obj.size
                is_target = files[name]['crc32c'] == obj.crc32c and files[name]['size'] == obj.size
                if not (is_prior or is_target):
                    matches = False
                    break
            if matches:
                resumed = True
                for key, obj in current.items():
                    name = key.split('/')[1]
                    if files[name]['crc32c'] == obj.crc32c and files[name]['size'] == obj.size:
                        verify_copy(files[name], obj, 'STANDARD')
                break
        if not resumed:
            raise ValueError('Latest dataset is neither the archived release nor this publish')
    return current


def publish(dataset, bucket, billing_project):
    date, graph_hash, metadata_hash, manifest = validate(dataset)
    with tempfile.TemporaryDirectory() as tmp:
        sums = Path(tmp) / 'SHA256SUMS'
        sums.write_text(f'{graph_hash}  graph.bin\n{metadata_hash}  metadata.sqlite\n'
                        f'{hashlib.sha256(manifest).hexdigest()}  manifest.json\n')
        # Stream compression through bounded buffers; the archive contains no history.
        root = Path(tmp)
        (root / 'manifest.json').write_bytes(manifest)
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
        files = {name: fingerprint(root / name) for name in PACKED}
        remote = open_bucket(bucket, billing_project)
        graph_format = json.loads(manifest).get('format', 'sdow-packed-v1')
        if graph_format not in GRAPH_FORMATS:
            raise ValueError('Unsupported packed graph format for publish')
        archive = inventory(remote, 'archive/')
        prefix = _archive_prefix(remote, archive, date, graph_format)
        for name in PACKED:
            existing = archive.get(prefix + name)
            if existing is not None:
                verify_copy(files[name], existing, 'COLDLINE')
        current = rotate(remote, date, files, graph_format)
        # Rotating a same-date older format may have filled the flat path.
        archive = inventory(remote, 'archive/')
        prefix = _archive_prefix(remote, archive, date, graph_format)
        for name in PACKED:
            existing = archive.get(prefix + name)
            if existing is not None:
                verify_copy(files[name], existing, 'COLDLINE')
        for name in PACKED:
            key = 'latest/' + name
            existing = current.get(key)
            if existing and existing.size == files[name]['size'] and existing.crc32c == files[name]['crc32c']:
                verify_copy(files[name], existing, 'STANDARD')
                continue
            obj = remote.blob(key)
            obj.storage_class = 'STANDARD'
            obj.cache_control = 'no-store'
            generation = existing.generation if existing else 0
            obj.upload_from_filename(str(root / name), if_generation_match=generation, checksum='crc32c')
            verify_copy(files[name], remote.get_blob(key), 'STANDARD')
        # A publication succeeds only when its immutable dated copy is complete.
        for name in ('manifest.json', 'graph.bin.gz', 'metadata.sqlite.gz', 'SHA256SUMS'):
            source = remote.get_blob('latest/' + name)
            verify_copy(files[name], source, 'STANDARD')
            copy_once(remote, source, prefix + name, 'COLDLINE')
    return f'gs://{bucket}/latest/'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--bucket', default='sdow-prod-datasets')
    parser.add_argument('--billing-project', required=True)
    args = parser.parse_args()
    print(publish(args.dataset, args.bucket, args.billing_project))


if __name__ == '__main__':
    main()
