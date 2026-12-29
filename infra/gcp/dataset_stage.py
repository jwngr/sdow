"""Stage pinned datasets and verify them without touching live history."""
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

if __package__:
    from . import app_release as app
    from .download_artifacts import artifact_object, MIN_FREE_BYTES
else:
    import app_release as app
    from download_artifacts import artifact_object, MIN_FREE_BYTES


def identifier(graph, metadata):
    return hashlib.sha256((app.checksum(graph) + app.checksum(metadata)).encode()).hexdigest()


def directory(item):
    if item['id'] == 'bootstrap':
        return app.ROOT / 'data'
    if item['id'] != identifier(item['graph'], item['metadata']):
        raise ValueError('Unexpected dataset ID')
    return app.ROOT / 'datasets' / item['id'] / 'data'


def verify(directory, graph, metadata, *, bootstrap=False):
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('Invalid dataset directory')
    if directory.stat().st_uid != 0 or directory.stat().st_mode & 0o022:
        raise ValueError('Dataset directory must be root-owned and not writable by service')
    for name, expected in [('graph.bin', graph), ('metadata.sqlite', metadata)]:
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError('Invalid dataset file')
        if path.stat().st_uid != 0 or path.stat().st_mode & (0o022 if bootstrap else 0o222):
            raise ValueError('Dataset file must be root-owned and read-only')
        with path.open('rb') as source:
            if hashlib.file_digest(source, 'sha256').hexdigest() != expected:
                raise ValueError('Dataset checksum mismatch: ' + name)


def prepare(bucket, prefix, graph, metadata):
    """Caller holds app.exclusive(); digests identify uncompressed contents."""
    name = identifier(graph, metadata)
    # Validate the prefix even when reusing a dataset.
    objects = [artifact_object(prefix, n) for n in ('graph.bin.gz', 'metadata.sqlite.gz')]
    if not re.fullmatch(r'[a-z0-9._-]+', bucket):
        raise ValueError('Invalid artifact bucket')
    parent = app.ROOT / 'datasets'
    parent.mkdir(mode=0o755, exist_ok=True)
    if parent.is_symlink() or not parent.is_dir() or parent.stat().st_uid != 0 or parent.stat().st_mode & 0o022:
        raise ValueError('Invalid datasets directory')
    directory = parent / name / 'data'
    if directory.parent.is_symlink():
        raise ValueError('Invalid dataset installation')
    origin = f'gs://{bucket}/{prefix}'
    if directory.parent.exists():
        # A cache hit cannot establish that another recovery location exists.
        if json.loads((directory.parent / '.ready').read_text()).get('origin') != origin:
            raise ValueError('Use the original verified dataset prefix for this installation')
        verify(directory, graph, metadata)
        return directory
    if shutil.disk_usage(parent).free < MIN_FREE_BYTES:
        raise OSError('Insufficient free disk space for dataset reserve')
    with tempfile.TemporaryDirectory(prefix='sdow-download-', dir=parent) as temp:
        staged = Path(temp) / 'dataset/data'
        staged.mkdir(mode=0o755, parents=True)
        for obj, filename, digest in zip(objects, ('graph.bin', 'metadata.sqlite'), (graph, metadata)):
            app.fetch(f'gs://{bucket}/{obj}', digest, staged / filename)
            (staged / filename).chmod(0o444)
        # fetch already verified both uncompressed digests while streaming.
        if shutil.disk_usage(parent).free < MIN_FREE_BYTES:
            raise OSError('Dataset would consume disk reserve')
        # Existing backends read the graph and bootstrap app digests from the parent.
        bootstrap = json.loads((app.ROOT / '.ready').read_text())
        digests = dict(bootstrap['digests'], graph=graph, metadata=metadata)
        (staged.parent / '.ready').write_text(json.dumps(dict(digests=digests, origin=origin)))
        staged.parent.rename(directory.parent)
    return directory


# Execute in the installed app's interpreter, under the service account, with a
# fresh history database. SDOW_VERIFY_GRAPH checks the metadata's graph digest.
_PROBE = r'''
import json, sqlite3, sys
from pathlib import Path
probe = json.loads(sys.argv[1])
db = sqlite3.connect(sys.argv[2])
db.executescript(Path(sys.argv[3]).read_text())
db.close()
from sdow.server import app, database
try:
    response = app.test_client().post('/paths', json={'source': probe['source'], 'target': probe['target']})
    if response.status_code != 200 or probe['path'] not in response.get_json().get('paths', []):
        raise RuntimeError('Unexpected offline search result')
finally:
    database.rust_search.close()
'''


def memory_limits():
    # Read only the two service settings we need. Never forward unrelated variables.
    settings = subprocess.check_output(
        ['systemctl', 'show', 'sdow-trial.service', '-p', 'Environment', '--value'],
        text=True, timeout=10)
    env = dict(item.split('=', 1) for item in shlex.split(settings))
    return {key: env[key] for key in ('SDOW_RUST_MAX_WORKER_MIB', 'SDOW_RUST_MAX_POOL_MIB')
            if key in env}


def preflight(root, data, probe):
    root, data = Path(root), Path(data)
    with tempfile.TemporaryDirectory(prefix='sdow-preflight-') as temp:
        scratch = Path(temp)
        shutil.chown(scratch, user='sdowtrial')
        history = scratch / 'searches.sqlite'
        env = {**memory_limits(), 'PATH': '/usr/bin:/bin', 'HOME': str(scratch), 'SDOW_DATA_DIR': str(data),
               'SDOW_SEARCHES_DATABASE': str(history), 'SDOW_RUST_SEARCH_BINARY': str(root / 'rust-search'),
               'SDOW_VERIFY_GRAPH': '1', 'SDOW_OFFLINE': '1'}
        subprocess.run(['/usr/sbin/runuser', '-u', 'sdowtrial', '--', str(root / 'venv/bin/python'), '-B', '-c', _PROBE,
                        json.dumps(probe), str(history), str(app.ROOT / 'createSearchesTable.sql')],
                       cwd=root, env=env, check=True, timeout=120)
