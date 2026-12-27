#!/usr/bin/env python3
"""Manually deploy a reviewed backend revision over an existing IAP SSH connection."""
import argparse
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
GCP = ROOT / 'infra/gcp'
sys.path.insert(0, str(ROOT))
from infra.gcp import build_bundle


def validate(target):
    for key in ('project', 'zone', 'instance', 'bucket'):
        if not re.fullmatch('[a-z][a-z0-9-]+', target[key]):
            raise ValueError('Invalid ' + key)
    if not re.fullmatch('[a-z_][a-z0-9_-]*', target['user']) or not target['id'].isdigit():
        raise ValueError('Invalid SSH user or instance ID')
    for key in ('app', 'graph', 'metadata'):
        if not re.fullmatch('[0-9a-f]{64}', target['digests'][key]):
            raise ValueError('Invalid bootstrap digest')
    probe = target['probe']
    if (not probe['source'] or not probe['target'] or len(probe['path']) < 2
            or not all(isinstance(i, int) and i > 0 for i in probe['path'])):
        raise ValueError('Supply a known successful search and expected path')


def remote(target, action, **kwargs):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        for name in ('app_release.py', 'activate_release.py', 'download_artifacts.py'):
            archive.write(GCP / name, name)
        archive.write(GCP / 'release_command.py', '__main__.py')
    # No user-writable staging directory on the VM. No project-wide SSH key changes.
    runner = """set -eu
file=$(mktemp)
trap 'rm -f "$file"' EXIT
cat > "$file"
python3 -I "$file" "$1" """
    config = {key: target[key] for key in ('project', 'zone', 'instance', 'id', 'bucket', 'digests', 'probe')}
    payload = json.dumps(dict(target=config, action=action, **kwargs))
    command = shlex.join(['sudo', '-n', 'sh', '-c', runner, 'release', payload])
    args = ['gcloud', 'compute', 'ssh', target['user'] + '@' + target['instance'],
            '--plain', '--tunnel-through-iap', '--project=' + target['project'], '--zone=' + target['zone'],
            '--ssh-flag=-i' + str(Path(target['key']).expanduser()), '--ssh-flag=-T',
            '--ssh-flag=-oBatchMode=yes', '--ssh-flag=-oStrictHostKeyChecking=yes',
            '--ssh-flag=-oUserKnownHostsFile=' + str(Path(target['hosts']).expanduser()),
            '--command=' + command]
    result = subprocess.run(args, input=stream.getvalue(), stdout=subprocess.PIPE, check=True)
    line = result.stdout.decode().splitlines()[-1]
    if not line.startswith('SDOW_RELEASE '):
        raise RuntimeError('Unknown result. Check status before retrying.')
    return json.loads(line.removeprefix('SDOW_RELEASE '))


def bundle(revision, temp):
    # Materialize only the allowlisted files from Git, never untracked working files.
    source = temp / 'source'
    for path, _ in build_bundle.entries(ROOT):
        relative = path.relative_to(ROOT)
        output = source / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(subprocess.check_output(['git', 'show', f'{revision}:{relative}'], cwd=ROOT))
    return build_bundle.build(temp / 'app.tar.gz', source)


def upload(target, path, uri):
    subprocess.run(['gcloud', 'storage', 'cp', '--project=' + target['project'],
                    '--if-generation-match=0', str(path), uri], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['status', 'deploy', 'rollback', 'bootstrap', 'recover'])
    parser.add_argument('--target', required=True, type=Path)
    parser.add_argument('--dry-run', action='store_true')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--revision')
    source.add_argument('--artifact', help='Existing gs://.../app.tar.gz#SHA256')
    args = parser.parse_args()
    target = json.loads(args.target.read_text())
    validate(target)
    if (args.action == 'deploy') != bool(args.revision or args.artifact):
        parser.error('Only deploy requires --revision or --artifact')
    revision = None
    if args.revision:
        revision = subprocess.check_output(['git', 'rev-parse', '--verify', '--end-of-options',
                                            args.revision + '^{commit}'], cwd=ROOT, text=True).strip()
    if args.artifact:
        uri, digest = args.artifact.rsplit('#', 1)
        if not uri.startswith('gs://' + target['bucket'] + '/') or not re.fullmatch('[a-f0-9]{64}', digest):
            parser.error('Expected a pinned artifact from the target bucket')
    print(args.action, target['project'], target['zone'], target['instance'], target['id'],
          revision or args.artifact or '', flush=True)
    if args.dry_run:
        return
    kwargs = {}
    if args.action == 'deploy':
        remote(target, 'status')
        if revision:
            with tempfile.TemporaryDirectory() as tmp:
                temp = Path(tmp)
                digest = bundle(revision, temp)
                uri = f"gs://{target['bucket']}/apps/{digest}/app.tar.gz"
                upload(target, temp / 'app.tar.gz', uri)
                record = temp / 'revision.json'
                record.write_text(json.dumps(dict(revision=revision, digest=digest, uri=uri)))
                upload(target, record, uri.replace('app.tar.gz', 'revision.json'))
        print('Artifact', uri + '#' + digest, flush=True)
        kwargs = dict(uri=uri, digest=digest)
    result = remote(target, args.action, **kwargs)
    print(json.dumps(result, sort_keys=True))
    if args.action != 'status':
        receipt = args.target.with_name(args.target.name + '.active')
        with tempfile.NamedTemporaryFile(dir=receipt.parent, delete=False, mode='w') as out:
            json.dump(dict(instance=target['id'], state=result), out)
        os.replace(out.name, receipt)


if __name__ == '__main__':
    main()
