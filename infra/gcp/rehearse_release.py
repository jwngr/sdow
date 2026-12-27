"""Destructive service rehearsal for an isolated, synthetic staging VM only."""
import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
from unittest import mock

if __package__:
    from . import activate_release as api, app_release as app, release_command as command
else:
    import activate_release as api
    import app_release as app
    import release_command as command


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def guard(instance_id):
    require(command.metadata('project/project-id') == 'sdow-staging', 'Staging only')
    require(command.metadata('instance/name').startswith('sdow-rehearse-'), 'Rehearsal VM only')
    require(command.metadata('instance/id') == instance_id, 'Unexpected instance ID')
    startup = command.metadata('instance/attributes/startup-script').splitlines()
    for line in ("export SDOW_ALLOW_EMPTY_HISTORY='1'", "Environment=SDOW_OFFLINE=1",
                 "export SDOW_HOSTNAME='lab.invalid'"):
        require(line in startup, 'Expected disposable offline bootstrap')
    require(not Path('/etc/sdow/active-backup-ip').exists(), 'Refusing an active backup source')
    command.check_backup()
    current = api.state()
    api.check_current(current)
    for key in ('active', 'previous'):
        app.installed(current[key])
    require(current['active'] != current['previous'], 'Prepare two different releases first')
    return current


def snapshot():
    files = [app.ROOT / '.ready', app.ROOT / 'data/graph.bin', app.ROOT / 'data/metadata.sqlite']
    identity = [(s.st_ino, s.st_size, s.st_mtime_ns) for s in map(Path.stat, files)]
    with sqlite3.connect(api.HISTORY.as_uri() + '?mode=ro', uri=True) as db:
        rows = db.execute('SELECT rowid,* FROM searches ORDER BY rowid LIMIT 1001').fetchall()
        require(0 < len(rows) < 1001, 'Expected a small synthetic history')
    return identity, api.HISTORY.stat().st_ino, rows


def check_preparation(active):
    manifest = json.loads((app.installed(active) / 'release.json').read_text())
    with tempfile.TemporaryDirectory(dir=app.ROOT / 'releases') as tmp:
        root = Path(tmp)
        try:
            app.fetch(manifest['uri'], '0' * 64, root / 'bad.tar.gz')
        except ValueError as error:
            require('checksum mismatch' in str(error), 'Unexpected download failure')
        else:
            raise RuntimeError('Bad digest accepted')
        require(not (root / 'bad.tar.gz').exists(), 'Bad artifact published')
        # Inject a compile error into a scratch copy after download. Skip only
        # environment preparation, so we exercise the actual installer and rustc.
        unpack, run = app.unpack, subprocess.run

        def broken(bundle, directory):
            unpack(bundle, directory)
            (directory / 'rust_search.rs').write_text('compile_error!("rehearsal");')

        def build_step(args, **kwargs):
            if args[0] not in ('python3', 'venv/bin/pip'):
                return run(args, stderr=subprocess.DEVNULL, **kwargs)

        with mock.patch.object(app, 'ROOT', root), mock.patch.object(app, 'unpack', broken), \
                mock.patch.object(subprocess, 'run', build_step):
            try:
                app.prepare(manifest['uri'], active)
            except subprocess.CalledProcessError as error:
                require(error.cmd[0] == 'rustc', 'Unexpected build failure')
            else:
                raise RuntimeError('Invalid Rust source compiled')
            require(not (root / 'releases' / active / 'release.json').exists(), 'Bad build published')


def fault(current, failure):
    active, candidate = current['active'], current['previous']
    original_override, original_verify = api.override, api.verify

    def config(release):
        text = original_override(release)
        if release == candidate and failure == 'startup':
            return text + 'ExecStart=\nExecStart=/usr/bin/false\nRestart=no\n'
        return text

    def verify(release, probe):
        if release == candidate:
            if failure == 'interrupt':
                raise KeyboardInterrupt
            if failure == 'search':
                probe = dict(probe, path=[-1, -2])
        original_verify(release, probe)

    start = time.monotonic()
    with mock.patch.object(api, 'override', config), mock.patch.object(api, 'verify', verify):
        try:
            api.activate(candidate, current['probe'])
        except KeyboardInterrupt:
            if failure != 'interrupt' or 'pending' not in api.state():
                raise
            api.recover()
        except RuntimeError as error:
            require(failure != 'interrupt' and 'restored and verified' in str(error), str(error))
            expected = 'Backend failed readiness' if failure == 'startup' else 'Unexpected search result'
            require(str(error.__cause__) == expected, 'Unexpected reason for rollback')
        else:
            raise RuntimeError('Fault did not trigger recovery')
    require(api.state() == current, 'Release record changed')
    api.check_current(current)
    api.verify(active, current['probe'])
    print(f'{failure} recovered in {time.monotonic()-start:.1f}s including probes', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--disposable-instance-id', required=True)
    args = parser.parse_args()
    with app.exclusive():
        current = guard(args.disposable_instance_id)
        before = snapshot()
        check_preparation(current['active'])
        for failure in ('search', 'startup', 'interrupt'):
            fault(current, failure)
        after = snapshot()
        require(before[:2] == after[:2], 'Dataset, bootstrap marker or history file changed')
        require(after[2][:len(before[2])] == before[2], 'Earlier history changed')
        subprocess.run(['systemctl', 'start', 'sdow-health.service'], check=True)
        print('Verified unchanged files, retained history and service health')


if __name__ == '__main__':
    main()
