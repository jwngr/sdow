"""Remote entry point. Runs from a temporary operator-supplied zip over IAP."""
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

if __package__:
    from . import activate_release as api, app_release as app
else:
    import activate_release as api
    import app_release as app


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


def run(request):
    target = request['target']
    action = request['action']
    current = inspect(target)
    if action == 'status':
        pid = subprocess.check_output(['systemctl', 'show', '-p', 'MainPID', '--value', api.SERVICE],
                                      text=True, timeout=10).strip()
        running = Path(f'/proc/{pid}/cwd').resolve()
        current['running'] = (api.BOOTSTRAP if running == app.ROOT else
                              running.name if running.parent == app.ROOT / 'releases' else None)
        return current
    if action == 'recover':
        api.recover()
    elif action in ('rollback', 'bootstrap'):
        release = current['previous'] if action == 'rollback' else api.BOOTSTRAP
        if not release:
            raise ValueError('No previous release')
        api.activate(release, target['probe'], rollback=True)
    elif action == 'deploy':
        api.check_current(current)
        check_backup()
        digest = app.checksum(request['digest'])
        app.prepare(request['uri'], digest)
        api.activate(digest, target['probe'])
    else:
        raise ValueError('Unknown action')
    return api.state()


if __name__ == '__main__':
    with app.exclusive():
        print('SDOW_RELEASE ' + json.dumps(run(json.loads(sys.argv[1]))))
