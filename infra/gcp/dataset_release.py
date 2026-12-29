"""Switch a complete dataset under the shared VM and deployment locks."""
import json
import subprocess
from pathlib import Path

if __package__:
    from . import activate_release as api, app_release as app, dataset_stage as stage
else:
    import activate_release as api
    import app_release as app
    import dataset_stage as stage


def state(target):
    path = api.CONTROL / 'dataset.json'
    if path.exists():
        return json.loads(path.read_text())
    return dict(active=dict(id=api.BOOTSTRAP, graph=target['digests']['graph'],
                            metadata=target['digests']['metadata'], probe=target['probe']), previous=None)


def directory(item):
    if item['id'] == api.BOOTSTRAP:
        return app.ROOT / 'data'
    if item['id'] != stage.identifier(item['graph'], item['metadata']):
        raise ValueError('Unexpected dataset ID')
    return app.ROOT / 'datasets' / item['id'] / 'data'


def override(item):
    if item['id'] == api.BOOTSTRAP:
        return None
    return f"[Service]\nEnvironment=SDOW_DATA_DIR={directory(item)}\n"


def selected_directory(env):
    # The server accepts per-file overrides, but a release must select one pair.
    if 'SDOW_DATABASE' in env or 'SDOW_GRAPH_PATH' in env:
        return None
    return env.get('SDOW_DATA_DIR')


def running():
    pid = subprocess.check_output(['systemctl', 'show', '-p', 'MainPID', '--value', api.SERVICE],
                                  text=True, timeout=10).strip()
    if pid == '0':
        return None
    try:
        env = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
    except (FileNotFoundError, ProcessLookupError):
        return None
    return selected_directory(dict(s.decode().split('=', 1) for s in env if s.startswith(b'SDOW_') and b'=' in s))


def status(data):
    return dict(data, running=running())


def check_configuration(data):
    if 'pending' in data:
        raise RuntimeError('Interrupted dataset activation. Run dataset recover first.')
    path = api.OVERRIDE.with_name('sdow-dataset.conf')
    if (path.read_text() if path.exists() else None) != override(data['active']):
        raise RuntimeError('Dataset override differs from recorded installation')


def switch(item, release):
    api.check_pause()
    path = api.OVERRIDE.with_name('sdow-dataset.conf')
    config = override(item)
    if config is not None:
        api.atomic(path, config)
    elif path.exists():
        path.unlink()
        api.sync_parent(path)
    api.restart(release, item['probe'])
    if running() != str(directory(item)):
        raise RuntimeError('Unexpected running dataset')


def change(request, data, release):
    action = request['action']
    current = data['active']
    record = api.CONTROL / 'dataset.json'
    if request['expected_selection'] != data:
        raise RuntimeError('Dataset selection changed since status')
    if action == 'dataset-recover':
        if 'pending' not in data:
            raise RuntimeError('No interrupted dataset deployment')
        switch(current, release)
        del data['pending']
        api.atomic(record, json.dumps(data))
        return status(data)

    check_configuration(data)
    if action == 'dataset-deploy':
        if running() != str(directory(current)):
            raise RuntimeError('Unexpected running dataset')
        api.verify(release, current['probe'])
        graph, metadata = request['graph'], request['metadata']
        new = dict(id=stage.identifier(graph, metadata), prefix=request['prefix'],
                   graph=graph, metadata=metadata, probe=request['probe'])
        if (graph, metadata) == (current['graph'], current['metadata']):
            raise ValueError('Dataset is already active')
        stage.prepare(request['target']['bucket'], new['prefix'], graph, metadata)
    elif action == 'dataset-rollback':
        new = data['previous']
        if not new:
            raise ValueError('No previous dataset')
        stage.verify(directory(new), new['graph'], new['metadata'], bootstrap=new['id'] == api.BOOTSTRAP)
    else:
        raise ValueError('Unknown dataset action')

    stage.preflight(api.directory(release), directory(new), new['probe'])
    api.check_pause()
    api.atomic(record, json.dumps(dict(data, pending=new)))
    try:
        switch(new, release)
    except Exception:
        # Leave the pending record intact if recovery itself fails.
        switch(current, release)
        api.atomic(record, json.dumps(data))
        raise RuntimeError('Dataset activation failed. Previous dataset restored and verified.')
    result = dict(active=new, previous=current)
    api.atomic(record, json.dumps(result))
    return status(result)
