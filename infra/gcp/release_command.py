"""Remote entry point. Runs from a temporary operator-supplied zip over IAP."""
import ipaddress
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

if __package__:
    from . import activate_release as api, app_release as app, dataset_release as dataset
else:
    import activate_release as api
    import app_release as app
    import dataset_release as dataset


def metadata(key):
    request = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/' + key,
                                     headers={'Metadata-Flavor': 'Google'})
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.read().decode()


def inspect(target):
    for field, key in [('project', 'project/project-id'), ('zone', 'instance/zone'),
                       ('instance', 'instance/name'), ('id', 'instance/id')]:
        if metadata(key).split('/')[-1] != target[field]:
            raise ValueError('Wrong VM identity')
    startup = metadata('instance/attributes/startup-script')
    if f"export SDOW_ARTIFACT_BUCKET='{target['bucket']}'" not in startup.splitlines():
        raise ValueError('Artifact bucket does not match bootstrap')
    ready = json.loads((app.ROOT / '.ready').read_text())
    if ready['digests'] != target['digests']:
        raise ValueError('Wrong bootstrap or dataset')
    for name in ('graph.bin', 'metadata.sqlite'):
        if (app.ROOT / 'data' / name).stat().st_size != ready['sizes'][name]:
            raise ValueError('Dataset size changed')
    return api.state()


def check_backup():
    marker = json.loads((api.HISTORY.parent / 'last_backup.json').read_text())
    if not marker.get('generation') or not 0 <= time.time() - marker['timestamp'] <= 86400:
        raise RuntimeError('Verify a fresh history backup before deploying')


SERVICE_IP = Path('/etc/sdow/active-backup-ip')


def serving_ip(expected):
    # The promotion marker survives a cutover on the old disk. Check live
    # ownership as well before allowing this VM to select a release.
    ip = str(ipaddress.IPv4Address(SERVICE_IP.read_text().strip()))
    if ip != metadata('instance/network-interfaces/0/access-configs/0/external-ip') or (
            expected is not None and ip != expected):
        raise ValueError('Target is not the active service IP holder')
    return ip


def backup_bucket():
    # Compare the loaded backup units, including any environment overrides,
    # before creating disposable history. Never return the entire environment.
    unit = subprocess.check_output(
        ['systemctl', 'show', 'sdow-backup.service', '-p', 'Environment', '--value'],
        text=True, timeout=10)
    bucket, = [value.split('=', 1)[1] for value in shlex.split(unit)
               if value.startswith('SDOW_BACKUP_BUCKET=')]
    if not bucket:
        raise ValueError('Missing backup bucket')
    return bucket


def initialize_candidate(current):
    if current['active'] != api.BOOTSTRAP or api.STATE.exists() or api.HISTORY.exists():
        raise ValueError('Expected a fresh candidate without history')
    state = subprocess.check_output(['systemctl', 'show', api.SERVICE, '-p', 'ActiveState', '--value'],
                                    text=True, timeout=10)
    if state.strip() != 'inactive':
        raise ValueError('Candidate service must be inactive')
    # Stage under root-owned control storage. Linking a complete database
    # fails atomically if a history transfer has already created the target.
    with tempfile.TemporaryDirectory(dir=api.CONTROL) as temp:
        path = Path(temp) / 'searches.sqlite'
        db = sqlite3.connect(path)
        try:
            db.executescript((app.ROOT / 'createSearchesTable.sql').read_text())
        finally:
            db.close()
        path.chmod(0o600)
        shutil.chown(path, user='sdowtrial', group='sdowtrial')
        os.link(path, api.HISTORY)
    subprocess.run(['systemctl', 'start', api.SERVICE], check=True, timeout=120)


def digest(current, target):
    if current['active'] == api.BOOTSTRAP:
        return target['digests']['app']
    return app.checksum(current['active'])


def artifact(current, target):
    sha = digest(current, target)
    if current['active'] == api.BOOTSTRAP:
        startup = metadata('instance/attributes/startup-script')
        prefix, = re.findall(r"^export SDOW_ARTIFACT_PREFIX='([a-zA-Z0-9_/-]*)'$", startup, re.M)
        uri = f"gs://{target['bucket']}/" + (prefix + '/' if prefix else '') + 'app.tar.gz'
    else:
        uri = json.loads((app.installed(sha) / 'release.json').read_text())['uri']
    return dict(uri=uri, sha256=sha)


def running_release():
    pid = subprocess.check_output(['systemctl', 'show', '-p', 'MainPID', '--value', api.SERVICE],
                                  text=True, timeout=10).strip()
    running = Path(f'/proc/{pid}/cwd').resolve()
    return (api.BOOTSTRAP if running == app.ROOT else
            running.name if running.parent == app.ROOT / 'releases' else None)


def verify_cutover(current, paused, active):
    # Never start a paused service or insert a probe into transferred history.
    api.check_configuration(current)
    properties = subprocess.check_output(
        ['systemctl', 'show', api.SERVICE, '-p', 'WorkingDirectory', '-p', 'NeedDaemonReload',
         '-p', 'ActiveState', '-p', 'Environment', '-p', 'EnvironmentFiles',
         '-p', 'PassEnvironment', '-p', 'UnsetEnvironment'], text=True, timeout=10)
    unit = dict(line.split('=', 1) for line in properties.splitlines())
    if (unit['NeedDaemonReload'] != 'no'
            or unit['WorkingDirectory'] != str(api.directory(current['active']))):
        raise RuntimeError('Loaded service does not match the selected release')
    # A later drop-in can override the recorded dataset even while the VM is paused.
    env = dict(item.split('=', 1) for item in shlex.split(unit['Environment']))
    indirect = any('SDOW_' in unit.get(key, '') for key in ('PassEnvironment', 'UnsetEnvironment'))
    if indirect or unit.get('EnvironmentFiles') or dataset.selected_directory(env) != str(dataset.directory(active)):
        raise RuntimeError('Loaded service does not match the selected dataset')
    if paused:
        if unit['ActiveState'] != 'inactive' or not (api.CONTROL / 'cutover-paused').exists():
            raise RuntimeError('Expected paused service')
    elif unit['ActiveState'] != 'active' or running_release() != current['active']:
        raise RuntimeError('Unexpected running release')


def run(request):
    target = request['target']
    action = request['action']
    current = inspect(target)
    if action == 'status':
        return dict(current, running=running_release())
    if action.startswith('dataset-'):
        data = dataset.state(target)
        if action == 'dataset-status':
            return dataset.status(data)
        api.check_current(current)
        serving_ip(request['ip'])
        if digest(current, target) != request['expected']:
            raise RuntimeError('Running app selection differs from the release record')
        if action == 'dataset-deploy':
            check_backup()
        return dataset.change(request, data, current['active'])

    data = dataset.state(target)
    dataset.check_configuration(data)
    if action == 'check-cutover':
        active = data['active']
        verify_cutover(current, request['paused'], active)
        if not request['paused'] and dataset.running() != str(dataset.directory(active)):
            raise RuntimeError('Unexpected running dataset')
        return dict(sha256=digest(current, target), dataset={k: active[k] for k in ('id', 'graph', 'metadata')})
    if action == 'recover':
        api.recover()
        return api.state()

    api.check_current(current)
    if action == 'backup-source':
        serving_ip(request['ip'])
        return dict(bucket=backup_bucket())
    if action in ('init-candidate', 'restore'):
        if SERVICE_IP.exists() or metadata('instance/network-interfaces/0/access-configs/0/external-ip') == request['ip']:
            raise ValueError('Expected an unpromoted candidate')
        if not request['serving_backup'] or backup_bucket() == request['serving_backup']:
            raise ValueError('Candidate requires an isolated backup bucket')
        if action == 'init-candidate':
            initialize_candidate(current)
            return current
    else:
        serving_ip(request['ip'])
        if action == 'reconcile':
            if digest(current, target) == request['expected']:
                raise RuntimeError('Already on the recorded release')
        elif action != 'publish' and digest(current, target) != request['expected']:
            raise RuntimeError('Release record differs from host. Check status and reconcile first.')

    if action == 'publish':
        api.verify(current['active'], data['active']['probe'])
    elif action == 'bootstrap':
        api.activate(api.BOOTSTRAP, target['probe'], rollback=True)
    elif action in ('deploy', 'restore', 'rollback', 'reconcile'):
        # Reconciliation can be needed precisely because the unrecorded
        # release has stopped working. Verify the destination, not the source.
        rollback = action in ('rollback', 'reconcile')
        if not rollback:
            check_backup()
        sha = app.checksum(request['digest'])
        app.prepare(request['uri'], sha)
        api.activate(sha, target['probe'], rollback=rollback)
    else:
        raise ValueError('Unknown action')
    result = api.state()
    api.check_current(result)
    if action not in ('restore', 'reconcile'):
        result['ip'] = serving_ip(request['ip'])
        result['artifact'] = artifact(result, target)
    return result


if __name__ == '__main__':
    with zipfile.ZipFile(sys.argv[0]) as archive:
        request = json.loads(archive.read('request.json'))
    with app.exclusive():
        print('SDOW_RELEASE ' + json.dumps(run(request)))
