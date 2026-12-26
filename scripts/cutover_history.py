#!/usr/bin/env python3
"""Snapshot and transfer SQLite search history for a simple VM cutover.

The source continues serving while the snapshot is taken. Searches committed
later are intentionally not included. This tool never changes traffic or stops
an instance; install only on a stopped candidate service.
"""
import argparse
import base64
import contextlib
import datetime
import hashlib
import json
import os
import pwd
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

REQUIRED_COLUMNS = {'source_id', 'target_id', 'duration', 'degrees_count', 'paths_count', 't'}
FORMAT = 'sdow-history-snapshot-v1'


def hashes(path):
    sha = hashlib.sha256()
    md5 = hashlib.md5()  # GCS supplies MD5 as a transfer checksum.
    with path.open('rb') as source:
        while chunk := source.read(4 * 1024 * 1024):
            sha.update(chunk)
            md5.update(chunk)
    return sha.hexdigest(), base64.b64encode(md5.digest()).decode('ascii')


def inspect_database(path):
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        result = db.execute('PRAGMA quick_check').fetchone()[0]
        if result != 'ok':
            raise ValueError('SQLite quick_check failed: ' + result)
        columns = {row[1] for row in db.execute('PRAGMA table_info(searches)')}
        if not REQUIRED_COLUMNS.issubset(columns):
            raise ValueError('Snapshot does not contain the expected searches table')
        return db.execute('SELECT COUNT(*) FROM searches').fetchone()[0]


def atomic_json(path, data):
    fd, name = tempfile.mkstemp(prefix='.manifest-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(data, out, sort_keys=True)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def snapshot(source, directory, reserve_bytes, stopped_service=None):
    if stopped_service:
        require_stopped(stopped_service)
    source = source.resolve(strict=True)
    directory = directory.resolve(strict=True)
    if not source.is_file() or not directory.is_dir():
        raise ValueError('Source must be a file and destination must be a directory')
    if reserve_bytes < 0:
        raise ValueError('Reserve must not be negative')
    wal = Path(str(source) + '-wal')
    needed = source.stat().st_size + (wal.stat().st_size if wal.exists() else 0) + reserve_bytes
    if shutil.disk_usage(directory).free < needed:
        raise ValueError('Not enough free disk space for the snapshot and reserve')
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    basename = 'history-' + stamp + '-' + uuid.uuid4().hex
    final = directory / (basename + '.sqlite')
    manifest = directory / (basename + '.json')
    fd, temp_name = tempfile.mkstemp(prefix='.history-', suffix='.partial', dir=directory)
    os.close(fd)
    temp = Path(temp_name)
    published = False
    try:
        with contextlib.closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=30)) as src:
            with contextlib.closing(sqlite3.connect(temp)) as dst:
                src.backup(dst, pages=256, sleep=0.1)
                # A WAL-mode source can leave a WAL-mode header in the copy.
                # Publish one self-contained file, without required sidecars.
                if dst.execute('PRAGMA journal_mode=DELETE').fetchone()[0].lower() != 'delete':
                    raise ValueError('Could not make the snapshot self-contained')
        rows = inspect_database(temp)
        if stopped_service:
            require_stopped(stopped_service)
        sha, md5 = hashes(temp)
        info = {'format': FORMAT, 'created_utc': stamp, 'snapshot_name': final.name,
                'bytes': temp.stat().st_size, 'sha256': sha, 'md5': md5, 'rows': rows}
        with temp.open('rb') as f:
            os.fsync(f.fileno())
        os.link(temp, final)  # Fails rather than replacing an existing file.
        published = True
        atomic_json(manifest, info)
        return manifest
    except BaseException:
        if published:
            final.unlink(missing_ok=True)
        raise
    finally:
        temp.unlink(missing_ok=True)
        for suffix in ('-wal', '-shm', '-journal'):
            Path(str(temp) + suffix).unlink(missing_ok=True)


def load_manifest(path):
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        raise ValueError('Unsupported snapshot manifest')
    if not re.fullmatch(r'history-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{32}\.sqlite', data.get('snapshot_name', '')):
        raise ValueError('Invalid snapshot name')
    if not isinstance(data.get('bytes'), int) or data['bytes'] <= 0:
        raise ValueError('Invalid snapshot size')
    if not isinstance(data.get('rows'), int) or data['rows'] < 0:
        raise ValueError('Invalid row count')
    if not re.fullmatch(r'[0-9a-f]{64}', data.get('sha256', '')):
        raise ValueError('Invalid snapshot checksum')
    try:
        raw_md5 = base64.b64decode(data.get('md5', ''), validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError('Invalid GCS checksum') from exc
    if len(raw_md5) != 16:
        raise ValueError('Invalid GCS checksum')
    return data


def gs_uri(value, require_generation=False):
    parsed = urlsplit(value)
    if parsed.scheme != 'gs' or not re.fullmatch(r'[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]', parsed.netloc):
        raise ValueError('Expected a gs:// bucket and object')
    if not parsed.path or parsed.path == '/' or parsed.query or '..' in parsed.path.split('/'):
        raise ValueError('Invalid GCS object path')
    if require_generation and not re.fullmatch(r'[0-9]+', parsed.fragment):
        raise ValueError('A pinned GCS object generation is required')
    if not require_generation and parsed.fragment:
        raise ValueError('Unexpected GCS object generation')
    return parsed


def run_gcloud(args, billing_project, timeout=3600, check=True):
    env = os.environ.copy()
    # Single-object uploads have an MD5 checksum; composite uploads may not.
    env['CLOUDSDK_STORAGE_PARALLEL_COMPOSITE_UPLOAD_ENABLED'] = 'False'
    command = ['gcloud', 'storage', *args]
    if billing_project:
        command.append('--billing-project=' + billing_project)
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=env, check=check)


def describe(uri, billing_project):
    response = run_gcloud(['objects', 'describe', uri, '--format=json'], billing_project)
    data = json.loads(response.stdout)
    if not isinstance(data, dict):
        raise ValueError('Unexpected GCS metadata')
    return data


def matches_remote(metadata, size, md5, sha=None):
    try:
        result = int(metadata['size']) == size and metadata['md5_hash'] == md5 and str(metadata['generation']).isdigit()
        if sha is not None:
            result = result and metadata.get('custom_fields', {}).get('sha256') == sha
        return result
    except (KeyError, ValueError, TypeError):
        return False


def require_private_bucket(bucket, billing_project, acl_mode):
    """Fail closed unless this exact bucket enforces public access prevention."""
    response = run_gcloud(['buckets', 'describe', 'gs://' + bucket, '--format=json'], billing_project)
    metadata = json.loads(response.stdout)
    if metadata.get('public_access_prevention') != 'enforced':
        raise ValueError('Transfer bucket must enforce public access prevention')
    uniform = metadata.get('uniform_bucket_level_access')
    if uniform is not (acl_mode == 'uniform'):
        raise ValueError('Transfer bucket access mode does not match the requested ACL mode')


def put_private(path, uri, billing_project, sha=None, attempts=3, acl_mode='private'):
    parsed = gs_uri(uri)
    if acl_mode not in ('private', 'uniform'):
        raise ValueError('Unsupported ACL mode')
    size = path.stat().st_size
    _, md5 = hashes(path)
    args = ['cp', '--if-generation-match=0']
    if acl_mode == 'private':
        args.append('--predefined-acl=private')
    if sha is not None:
        args.append('--custom-metadata=sha256=' + sha)
    args.extend([str(path), uri])
    for attempt in range(attempts):
        require_private_bucket(parsed.netloc, billing_project, acl_mode)
        failure = None
        try:
            run_gcloud(args, billing_project)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            failure = exc
        # The upload might have succeeded despite a lost response. The name is
        # unique, upload requires nonexistence, and the content must match.
        try:
            metadata = describe(uri, billing_project)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, ValueError):
            metadata = None
        if metadata and matches_remote(metadata, size, md5, sha):
            return str(metadata['generation'])
        if metadata:
            raise ValueError('Existing object does not match the snapshot; refusing to overwrite')
        if attempt + 1 == attempts:
            raise RuntimeError('Upload could not be verified; retry publish with the same manifest') from failure
        time.sleep(min(2 ** attempt, 4))
    raise AssertionError('unreachable')


def publish(manifest_path, bucket, billing_project, acl_mode='private'):
    if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]', bucket):
        raise ValueError('Invalid bucket name')
    info = load_manifest(manifest_path)
    source = manifest_path.parent / info['snapshot_name']
    if not source.is_file() or source.stat().st_size != info['bytes'] or hashes(source) != (info['sha256'], info['md5']):
        raise ValueError('Snapshot does not match its manifest')
    uri = 'gs://' + bucket + '/cutovers/' + info['snapshot_name']
    generation = put_private(source, uri, billing_project, sha=info['sha256'], acl_mode=acl_mode)
    published = dict(info, object_uri=uri, generation=generation)
    # A separate, immutable private manifest lets the candidate identify and
    # verify the exact object generation without copying credentials or state.
    with tempfile.TemporaryDirectory(prefix='sdow-cutover-manifest-') as directory:
        path = Path(directory) / 'manifest.json'
        atomic_json(path, published)
        manifest_uri = uri + '.json'
        manifest_generation = put_private(path, manifest_uri, billing_project, acl_mode=acl_mode)
    return manifest_uri + '#' + manifest_generation


def require_stopped(service):
    if not re.fullmatch(r'[A-Za-z0-9_.@-]+\.service', service):
        raise ValueError('Invalid systemd service name')
    result = subprocess.run(['systemctl', 'show', service, '--property=LoadState', '--property=ActiveState'],
                            capture_output=True, text=True, timeout=30, check=True)
    values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    if values.get('LoadState') != 'loaded' or values.get('ActiveState') != 'inactive':
        raise ValueError('Candidate service must be loaded and inactive before installation')


def download_verified(uri, destination, expected_size, expected_sha, billing_project, attempts):
    for attempt in range(attempts):
        destination.unlink(missing_ok=True)
        try:
            run_gcloud(['cp', uri, str(destination)], billing_project)
            if destination.stat().st_size == expected_size and hashes(destination)[0] == expected_sha:
                return
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
            pass
        destination.unlink(missing_ok=True)
        if attempt + 1 < attempts:
            time.sleep(min(2 ** attempt, 4))
    raise RuntimeError('Download failed or checksum did not match; retry install with the same manifest')


def install(manifest_uri, destination, service, owner, billing_project, attempts, replace):
    manifest_ref = gs_uri(manifest_uri, require_generation=True)
    if attempts < 1 or attempts > 10:
        raise ValueError('Attempts must be between 1 and 10')
    destination = destination.absolute()
    if not destination.parent.is_dir():
        raise ValueError('Destination directory does not exist')
    require_stopped(service)
    if destination.exists() and not replace:
        raise ValueError('Destination already exists; use --replace only for a disposable candidate history')
    if any(Path(str(destination) + suffix).exists() for suffix in ('-wal', '-shm', '-journal')):
        raise ValueError('SQLite journal files exist; inspect them before replacing the database')
    with tempfile.TemporaryDirectory(prefix='.sdow-install-', dir=destination.parent) as directory:
        os.chmod(directory, 0o700)
        root = Path(directory)
        manifest = root / 'manifest.json'
        # Manifest downloads also retry; the generation pins their contents.
        for attempt in range(attempts):
            manifest.unlink(missing_ok=True)
            try:
                run_gcloud(['cp', manifest_uri, str(manifest)], billing_project, timeout=120)
                if manifest.stat().st_size > 65536:
                    raise ValueError('Manifest is unexpectedly large')
                info = load_manifest(manifest)
                break
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
                if attempt + 1 == attempts:
                    raise RuntimeError('Could not download manifest; retry install')
                time.sleep(min(2 ** attempt, 4))
        obj = gs_uri(info.get('object_uri', ''))
        if obj.netloc != manifest_ref.netloc or not re.fullmatch(r'[0-9]+', str(info.get('generation', ''))):
            raise ValueError('Manifest points to an invalid object')
        if obj.path != '/cutovers/' + info['snapshot_name'] or manifest_ref.path != obj.path + '.json':
            raise ValueError('Manifest and snapshot object do not match')
        candidate = root / 'history.sqlite'
        download_verified(info['object_uri'] + '#' + str(info['generation']), candidate,
                          info['bytes'], info['sha256'], billing_project, attempts)
        if inspect_database(candidate) != info['rows']:
            raise ValueError('Downloaded snapshot row count does not match')
        require_stopped(service)
        if destination.exists() and not replace:
            raise ValueError('Destination appeared during download; refusing to replace it')
        if any(Path(str(destination) + suffix).exists() for suffix in ('-wal', '-shm', '-journal')):
            raise ValueError('SQLite journal appeared during download; refusing to replace it')
        account = pwd.getpwnam(owner)
        os.chown(candidate, account.pw_uid, account.pw_gid)
        os.chmod(candidate, 0o600)
        with candidate.open('rb') as f:
            os.fsync(f.fileno())
        os.replace(candidate, destination)
        dirfd = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
        return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('snapshot', help='create a consistent local snapshot while the source runs')
    p.add_argument('--source', type=Path, required=True)
    p.add_argument('--directory', type=Path, required=True)
    p.add_argument('--reserve-bytes', type=int, default=2 * 1024**3)
    p.add_argument('--stopped-service', help='require this service to remain stopped while snapshotting')
    p = sub.add_parser('publish', help='upload the snapshot and manifest as private immutable objects')
    p.add_argument('--manifest', type=Path, required=True)
    p.add_argument('--bucket', required=True)
    p.add_argument('--billing-project', default='')
    p.add_argument('--acl-mode', choices=('private', 'uniform'), default='private')
    p = sub.add_parser('install', help='verify and install the snapshot on an inactive candidate')
    p.add_argument('--manifest-uri', required=True)
    p.add_argument('--destination', type=Path, required=True)
    p.add_argument('--service', required=True)
    p.add_argument('--owner', required=True)
    p.add_argument('--billing-project', default='')
    p.add_argument('--attempts', type=int, default=3)
    p.add_argument('--replace', action='store_true', help='replace an existing disposable candidate history')
    args = parser.parse_args()
    try:
        if args.command == 'snapshot':
            print(snapshot(args.source, args.directory, args.reserve_bytes, args.stopped_service))
        elif args.command == 'publish':
            print(publish(args.manifest, args.bucket, args.billing_project, args.acl_mode))
        else:
            result = install(args.manifest_uri, args.destination, args.service, args.owner,
                             args.billing_project, args.attempts, args.replace)
            print(json.dumps({'rows': result['rows'], 'sha256': result['sha256']}))
    except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError, RuntimeError) as exc:
        print('cutover history: ' + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
