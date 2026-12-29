"""Switch a complete dataset under the shared VM and deployment locks."""
import json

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


def override(item):
    if item['id'] == api.BOOTSTRAP:
        return None
    return f"[Service]\nEnvironment=SDOW_DATA_DIR={stage.directory(item)}\n"


def status(data):
    return dict(data, running=api.running_dataset())


def check_configuration(data):
    if 'pending' in data:
        raise RuntimeError('Interrupted dataset activation. Run dataset recover first.')
    path = api.OVERRIDE.with_name('sdow-dataset.conf')
    if (path.read_text() if path.exists() else None) != override(data['active']):
        raise RuntimeError('Dataset override differs from recorded installation')


def verify_files(item):
    stage.verify(stage.directory(item), item['graph'], item['metadata'], bootstrap=item['id'] == api.BOOTSTRAP)


def switch(item, release):
    api.check_pause()
    path = api.OVERRIDE.with_name('sdow-dataset.conf')
    config = override(item)
    if config is not None:
        api.atomic(path, config)
    elif path.exists():
        path.unlink()
        api.sync_parent(path)
    api.restart(release, item['probe'], stage.directory(item))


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
        verify_files(new)
    else:
        raise ValueError('Unknown dataset action')

    stage.preflight(api.directory(release), stage.directory(new), new['probe'])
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
