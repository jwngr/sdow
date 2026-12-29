"""Switch only the API service. The caller holds app_release.exclusive()."""
import json
import os
import shlex
import sqlite3
import subprocess
import time
import urllib.request
from contextlib import closing, nullcontext
from pathlib import Path

if __package__:
    from . import app_release as app, dataset_stage as stage
else:
    import app_release as app
    import dataset_stage as stage

SERVICE = 'sdow-trial.service'
UNIT = Path('/etc/systemd/system') / SERVICE
OVERRIDE = UNIT.with_name(SERVICE + '.d') / 'sdow-release.conf'
CONTROL = Path('/var/lib/sdow-control')
STATE = CONTROL / 'application.json'
HISTORY = Path('/var/lib/sdow/searches.sqlite')
BOOTSTRAP = 'bootstrap'
HISTORY_PROBE_HEADER = 'X-Sdow-History-Probe'


def state():
    if not STATE.exists():
        return {'active': BOOTSTRAP, 'previous': None}
    return json.loads(STATE.read_text())


def atomic(path, text):
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix('.new')
    with tmp.open('w') as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    tmp.replace(path)
    sync_parent(path)


def sync_parent(path):
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def directory(release):
    return app.ROOT if release == BOOTSTRAP else app.installed(release)


def override(release):
    if release == BOOTSTRAP:
        return None
    root = app.ROOT / 'releases' / app.checksum(release)
    prefix = f'ExecStart={app.ROOT}/venv/bin/gunicorn '
    args, = [line[len(prefix):] for line in UNIT.read_text().splitlines() if line.startswith(prefix)]
    return (f'[Service]\nWorkingDirectory={root}\n'
            f'Environment=SDOW_RUST_SEARCH_BINARY={root}/rust-search\n'
            f'Environment=SDOW_APP_SHA256={release}\n'
            f'ExecStart=\nExecStart={root}/venv/bin/gunicorn {args}\n')


def check_pause():
    if (CONTROL / 'cutover-paused').exists():
        raise RuntimeError('History cutover in progress')


def check_current(current):
    check_pause()
    check_configuration(current)


def check_configuration(current):
    # A cutover must also check the installed override while writes are paused.
    if 'pending' in current:
        raise RuntimeError('Interrupted deployment. Run recover first.')
    actual = OVERRIDE.read_text() if OVERRIDE.exists() else None
    if actual != override(current['active']):
        raise RuntimeError('Release override differs from the recorded installation')


def selected_directory(env):
    # The server accepts per-file overrides, but a release must select one pair.
    if 'SDOW_DATABASE' in env or 'SDOW_GRAPH_PATH' in env:
        return None
    return env.get('SDOW_DATA_DIR')


def main_pid():
    return subprocess.check_output(['systemctl', 'show', '-p', 'MainPID', '--value', SERVICE],
                                   text=True, timeout=10).strip()


def running_dataset(pid=None):
    if pid is None:
        pid = main_pid()
    if pid == '0':
        return None
    try:
        env = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
    except (FileNotFoundError, ProcessLookupError):
        return None
    return selected_directory(dict(s.decode().split('=', 1) for s in env if s.startswith(b'SDOW_') and b'=' in s))


def loaded_unit():
    properties = subprocess.check_output(
        ['systemctl', 'show', SERVICE, '-p', 'WorkingDirectory', '-p', 'NeedDaemonReload',
         '-p', 'ActiveState', '-p', 'Environment', '-p', 'EnvironmentFiles',
         '-p', 'PassEnvironment', '-p', 'UnsetEnvironment'], text=True, timeout=10)
    return dict(line.split('=', 1) for line in properties.splitlines())


def check_loaded_dataset(unit, expected):
    # A later drop-in can override the recorded dataset even while the VM is paused.
    env = dict(item.split('=', 1) for item in shlex.split(unit['Environment']))
    indirect = any('SDOW_' in unit.get(key, '') for key in ('PassEnvironment', 'UnsetEnvironment'))
    if indirect or unit.get('EnvironmentFiles') or selected_directory(env) != str(expected):
        raise RuntimeError('Loaded service does not match the selected dataset')


def recorded_dataset():
    record = CONTROL / 'dataset.json'
    if not record.exists():
        return app.ROOT / 'data'
    return stage.directory(json.loads(record.read_text())['active'])


def verify(release, probe, data_dir=None):
    deadline = time.monotonic() + 30
    while True:
        try:
            with urllib.request.urlopen('http://127.0.0.1:8000/ok', timeout=2) as response:
                if response.status == 200:
                    supports_history_probe = response.headers.get(HISTORY_PROBE_HEADER) == 'supported'
                    break
        except OSError:
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError('Backend failed readiness')
        time.sleep(0.5)
    pid = main_pid()
    root = directory(release)
    if Path(f'/proc/{pid}/cwd').resolve() != root:
        raise RuntimeError('Unexpected running release')
    if data_dir is None:
        data_dir = recorded_dataset()
        check_loaded_dataset(loaded_unit(), data_dir)
    if running_dataset(pid) != str(data_dir):
        raise RuntimeError('Unexpected running dataset')
    body = json.dumps({'source': probe['source'], 'target': probe['target']}).encode()
    headers = {'Content-Type': 'application/json'}
    # Already-retained bundles have no history acknowledgement. Preserve
    # their row-based check so bootstrap and emergency rollback still work.
    db_context = nullcontext() if supports_history_probe else closing(
        sqlite3.connect(HISTORY.as_uri() + '?mode=ro', uri=True))
    with db_context as db:
        if supports_history_probe:
            headers[HISTORY_PROBE_HEADER] = '1'
        else:
            before = db.execute('SELECT coalesce(max(rowid),0) FROM searches').fetchone()[0]
        request = urllib.request.Request('http://127.0.0.1:8000/paths', data=body, headers=headers)
        with urllib.request.urlopen(request, timeout=40) as response:
            paths = json.load(response)['paths']
            history = response.headers.get(HISTORY_PROBE_HEADER)
        if probe['path'] not in paths:
            raise RuntimeError('Unexpected search result')
        if supports_history_probe:
            written = history == 'written'
        else:
            path = probe['path']
            written = db.execute('SELECT 1 FROM searches WHERE rowid > ? AND source_id=? AND target_id=?',
                                 (before, path[0], path[-1])).fetchone() is not None
        if not written:
            raise RuntimeError('Search history write failed')


def switch(release, probe):
    check_pause()
    directory(release)
    config = override(release)
    if config is None:
        if OVERRIDE.exists():
            OVERRIDE.unlink()
            sync_parent(OVERRIDE)
    else:
        atomic(OVERRIDE, config)
    restart(release, probe)


def restart(release, probe, data_dir=None):
    if data_dir is None:
        data_dir = recorded_dataset()
    check_pause()
    subprocess.run(['systemctl', 'daemon-reload'], check=True, timeout=120)
    check_loaded_dataset(loaded_unit(), data_dir)
    for action in ('reset-failed', 'restart'):
        check_pause()
        subprocess.run(['systemctl', action, SERVICE], check=True, timeout=120)
    verify(release, probe, data_dir)


def recover():
    current = state()
    if 'pending' not in current:
        raise RuntimeError('No interrupted activation')
    pending = current.pop('pending')
    switch(current['active'], pending['probe'])
    atomic(STATE, json.dumps(current))


def activate(target, probe, *, rollback=False):
    current = state()
    check_current(current)
    # The known search belongs to the installed dataset, even on app rollback.
    dataset = CONTROL / 'dataset.json'
    if dataset.exists():
        probe = json.loads(dataset.read_text())['active']['probe']
    elif rollback:
        probe = current.get('probe', probe)
    if target == current['active']:
        verify(target, probe)
        return
    directory(target)
    before = current['active']
    if not rollback:
        verify(before, probe)
        check_pause()
    atomic(STATE, json.dumps(dict(current, pending={'target': target, 'probe': probe})))
    try:
        switch(target, probe)
    except Exception as error:
        try:
            recover()
        except Exception as recovery:
            raise RuntimeError('Rollback unverified. Inspect service and run recover.') from recovery
        raise RuntimeError('Activation failed. Previous service restored and verified.') from error
    atomic(STATE, json.dumps({'active': target, 'previous': before, 'probe': probe}))
