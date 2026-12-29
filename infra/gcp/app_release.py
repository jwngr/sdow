"""Stage a trusted, checksum-pinned backend bundle without touching the running service."""
import fcntl
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

if __package__:
    from .download_artifacts import download, MIN_FREE_BYTES
else:
    from download_artifacts import download, MIN_FREE_BYTES

ROOT = Path('/opt/sdow')
LOCK = Path('/run/sdow-bootstrap.lock')


@contextmanager
def exclusive():
    # Share the bootstrap lock so a boot and a manual deployment cannot overlap.
    with LOCK.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = os.umask(0o022)
        try:
            yield
        finally:
            os.umask(previous)


def checksum(value):
    if not re.fullmatch('[0-9a-f]{64}', value):
        raise ValueError('Expected a SHA-256 digest')
    return value


def fetch(uri, digest, destination):
    if not re.fullmatch(r'gs://[a-z0-9._-]+/(?:[a-zA-Z0-9_-]+/)*(?:app\.tar|graph\.bin|metadata\.sqlite)\.gz', uri):
        raise ValueError('Expected a Cloud Storage deployment artifact')
    bucket, key = uri[5:].split('/', 1)
    url = f'https://storage.googleapis.com/download/storage/v1/b/{bucket}/o/'
    url += urllib.parse.quote(key, safe='') + '?alt=media'
    request = urllib.request.Request(
        'http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token',
        headers={'Metadata-Flavor': 'Google'})
    with urllib.request.urlopen(request, timeout=10) as response:
        token = json.load(response)['access_token']
    download(url, destination, checksum(digest), token, compressed=not key.endswith('app.tar.gz'))


def unpack(bundle, directory):
    # Bootstrap-only helpers and SQL never become part of an app release.
    with tarfile.open(bundle, 'r:gz') as archive:
        total = 0
        for member in archive:
            name = member.name
            total += member.size
            if not member.isfile() or total > 16 * 1024**2:
                raise ValueError('Invalid application archive')
            if re.fullmatch(r'deploy/[a-z_-]+\.(sh|py|conf)|createSearchesTable\.sql', name):
                continue
            if not re.fullmatch(r'sdow/[a-z_]+\.py|requirements\.lock|rust_search\.rs|rust-search', name):
                raise ValueError('Unexpected application file')
            target = directory / name
            target.parent.mkdir(exist_ok=True)
            with archive.extractfile(member) as source, target.open('xb') as out:
                shutil.copyfileobj(source, out)
            if name == 'rust-search':
                target.chmod(0o755)


def build(directory):
    def run(*args):
        subprocess.run(args, cwd=directory, check=True, timeout=300)

    prebuilt = (directory / 'rust-search').is_file()
    if not prebuilt and not (directory / 'rust_search.rs').is_file():
        raise ValueError('Application bundle is missing its Rust worker')
    run('python3', '-m', 'venv', 'venv')
    run('venv/bin/pip', '--disable-pip-version-check', 'install', '--no-cache-dir',
        '--require-hashes', '--only-binary=:all:', '-r', 'requirements.lock')
    if not prebuilt:
        # Historic bundles are still used for rollback and replacement recovery.
        run('rustc', '--edition=2021', '-O', 'rust_search.rs', '-o', 'rust-search')
    run('venv/bin/python', '-I', '-c', 'import flask, gunicorn, google.cloud.logging')
    run('python3', '-I', '-m', 'compileall', '-q', 'sdow')


def installed(digest):
    directory = ROOT / 'releases' / checksum(digest)
    manifest = json.loads((directory / 'release.json').read_text())
    if manifest['sha256'] != digest:
        raise ValueError('Mismatched release')
    validate(directory)
    return directory


def validate(directory):
    if (not (directory / 'sdow/server.py').is_file()
            or not all(os.access(directory / p, os.X_OK) for p in ('venv/bin/gunicorn', 'rust-search'))):
        raise ValueError('Incomplete application release')


def finish_retirement(retired, digest):
    marker = retired / '.retiring'
    interrupted = retired / 'interrupted'
    if (retired.is_symlink() or not retired.is_dir()
            or marker.is_symlink() or not marker.is_file() or marker.read_text() != digest
            or interrupted.is_symlink()
            or set(retired.iterdir()) - {marker, interrupted}):
        raise ValueError('Refusing to remove an unknown retirement directory')
    if interrupted.exists():
        shutil.rmtree(interrupted)
    # Keep the marker throughout recursive cleanup. Detach the marker-only
    # directory atomically before the temporary directory removes it.
    with tempfile.TemporaryDirectory(dir=retired.parent) as temp:
        retired.rename(Path(temp) / 'finished-retirement')


def sync_release(directory):
    # Flush this filesystem before making a prepared release selectable. A VM
    # reset can otherwise leave freshly installed Python files empty even after
    # readiness checks have succeeded from the page cache.
    subprocess.run(['sync', '-f', str(directory)], check=True, timeout=300)


def prepare(uri, digest):
    """Caller holds exclusive() through preparation and any subsequent activation."""
    if not uri.endswith('/app.tar.gz'):
        raise ValueError('Expected an app bundle')
    directory = ROOT / 'releases' / checksum(digest)
    marker = directory / 'release.json'
    if directory.is_symlink() or marker.is_symlink():
        raise ValueError('Refusing to replace an unknown release directory')
    if marker.exists():
        directory = installed(digest)
        if json.loads(marker.read_text())['uri'] != uri:
            # Repair the recovery location only after verifying the new object.
            with tempfile.TemporaryDirectory(dir=directory.parent) as temp:
                fetch(uri, digest, Path(temp) / 'app.tar.gz')
                replacement = Path(temp) / 'release.json'
                replacement.write_text(json.dumps(dict(uri=uri, sha256=digest)))
                replacement.replace(marker)
        sync_release(directory)
        return directory
    pending = directory / '.building'
    retired = directory.with_suffix('.retired')
    if retired.is_symlink() or retired.exists():
        finish_retirement(retired, digest)
    if directory.exists():
        if pending.is_symlink() or not pending.is_file():
            raise ValueError('Refusing to replace an unknown release directory')
        # Reclaim an incomplete build before reserving room for its replacement.
        with tempfile.TemporaryDirectory(dir=directory.parent) as temp:
            retiring = Path(temp) / 'retiring'
            retiring.mkdir(mode=0o700)
            (retiring / '.retiring').write_text(digest)
            retiring.rename(retired)
        directory.rename(retired / 'interrupted')
        finish_retirement(retired, digest)
    if shutil.disk_usage(ROOT).free < MIN_FREE_BYTES + 1024**3:
        raise OSError('Insufficient space for release and reserve')
    directory.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory.parent) as temp:
        scratch = Path(temp)
        bundle = scratch / 'app.tar.gz'
        fetch(uri, digest, bundle)
        # Publish the directory with its retry marker already inside.
        staged = scratch / 'building'
        staged.mkdir()
        (staged / pending.name).write_text(json.dumps({'uri': uri, 'sha256': digest}))
        sync_release(staged)
        staged.rename(directory)
        sync_release(directory)
        # Virtualenv scripts embed absolute paths, so build in the final directory.
        unpack(bundle, directory)
        build(directory)
        if shutil.disk_usage(ROOT).free < MIN_FREE_BYTES:
            raise OSError('Release would consume disk reserve')
        validate(directory)
        sync_release(directory)
        pending.replace(marker)
        sync_release(directory)
    return installed(digest)
