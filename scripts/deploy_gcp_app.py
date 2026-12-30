#!/usr/bin/env python3
"""Manually deploy a reviewed backend revision over an existing IAP SSH connection."""
import argparse
import hashlib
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
from google.api_core.exceptions import PreconditionFailed

from scripts import iap_ssh, release_record as releases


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
    config = {key: target[key] for key in ('project', 'zone', 'instance', 'id', 'bucket', 'digests', 'probe')}
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        for name in ('app_release.py', 'activate_release.py', 'download_artifacts.py',
                     'dataset_release.py', 'dataset_stage.py'):
            archive.write(GCP / name, name)
        archive.write(GCP / 'release_command.py', '__main__.py')
        # Keep the request out of SSH argv, process listings and sudo logs.
        archive.writestr('request.json', json.dumps(dict(target=config, action=action, **kwargs)))
    # No user-writable staging directory on the VM. No project-wide SSH key changes.
    runner = """set -eu
file=$(mktemp)
trap 'rm -f "$file"' EXIT
cat > "$file"
python3 -I "$file" """
    command = shlex.join(['sudo', '-n', 'sh', '-c', runner])
    result = run_ssh(target, command, input=stream.getvalue())
    line = result.stdout.decode().strip().split('\n')[-1]
    if not line.startswith('SDOW_RELEASE '):
        raise RuntimeError('Unknown result. Check status before retrying.')
    return json.loads(line.removeprefix('SDOW_RELEASE '))


class SSHError(RuntimeError):
    pass


def run_ssh(target, command, **kwargs):
    # gcloud stderr and subprocess exceptions can echo private SSH arguments.
    try:
        result = subprocess.run(ssh_command(target, command), capture_output=True, **kwargs)
    except (OSError, subprocess.SubprocessError):
        raise SSHError('SSH failed. Check VM status before retrying.') from None
    if result.returncode:
        raise SSHError(f'SSH command failed (exit {result.returncode}). Check VM status before retrying.')
    return result


def ssh_command(target, command):
    multiplexed = iap_ssh.active_ssh_command(target, command)
    if multiplexed is not None:
        return multiplexed
    return ['gcloud', 'compute', 'ssh', target['user'] + '@' + target['instance'],
            '--plain', '--tunnel-through-iap', '--project=' + target['project'], '--zone=' + target['zone'],
            '--ssh-flag=-i' + str(Path(target['key']).expanduser()), '--ssh-flag=-T',
            '--ssh-flag=-oBatchMode=yes', '--ssh-flag=-oStrictHostKeyChecking=yes',
            '--ssh-flag=-oUserKnownHostsFile=' + str(Path(target['hosts']).expanduser()),
            '--command=' + command]


def bundle(revision, temp):
    # Only a successful push build for this exact commit on canonical main
    # can supply the production bundle. PR artifacts are never selected here.
    github = ['gh', 'run']
    repo = ['--repo', 'jwngr/sdow']
    fields = 'attempt,headSha,status,conclusion'
    runs = json.loads(subprocess.check_output([
        *github, 'list', *repo, '--workflow', 'backend-ci.yml', '--branch', 'main',
        '--event', 'push', '--commit', revision, '--status', 'success',
        '--limit', '1', '--json', 'databaseId,' + fields,
    ], cwd=ROOT))
    if not runs:
        raise ValueError('No successful Backend CI build for this commit on main')
    run = runs[0]
    run_id = str(run.pop('databaseId'))
    if (run['headSha'], run['status'], run['conclusion']) != (revision, 'completed', 'success'):
        raise ValueError('No successful Backend CI build for this commit on main')
    subprocess.run([
        *github, 'download', run_id, *repo,
        '--name', 'backend-app-' + revision, '--dir', str(temp),
    ], cwd=ROOT, check=True)
    # A rerun can replace the artifact under this run ID. Only promote a
    # download if it came from the same completed attempt we selected.
    current = json.loads(subprocess.check_output([
        *github, 'view', run_id, *repo, '--json', fields,
    ], cwd=ROOT))
    if current != run:
        raise ValueError('Backend CI reran while downloading its release; retry after it completes')
    with (temp / 'app.tar.gz').open('rb') as artifact:
        return hashlib.file_digest(artifact, 'sha256').hexdigest()


def upload(bucket, path, name):
    try:
        bucket.blob(name).upload_from_filename(str(path), if_generation_match=0)
    except PreconditionFailed as error:
        existing = bucket.get_blob(name)
        if existing is None or existing.download_as_bytes(if_generation_match=existing.generation) != path.read_bytes():
            raise ValueError('Stored release file does not match the CI release') from error


def revision_artifact(bucket, revision, temp):
    digest = bundle(revision, temp)
    prefix = f'apps/{digest}'
    uri = f'gs://{bucket.name}/{prefix}/app.tar.gz'
    upload(bucket, temp / 'app.tar.gz', prefix + '/app.tar.gz')
    revision_file = temp / 'revision.json'
    revision_file.write_text(json.dumps(dict(revision=revision, digest=digest, uri=uri)))
    upload(bucket, revision_file, f'{prefix}/revisions/{revision}.json')
    return uri, digest


CANDIDATE_ACTIONS = ('init-candidate', 'restore')


def change(target, action, bucket, selected, generation, new=None, *, serving=None):
    if action == 'recover':
        return remote(target, action)
    args = {'ip': selected['ip'] if selected else None}
    if action != 'publish':
        args['expected'] = selected['active']['sha256']
    if action in CANDIDATE_ACTIONS:
        if (serving['project'] != target['project'] or serving['bucket'] != target['bucket']
                or serving['id'] == target['id']):
            raise ValueError('Expected distinct hosts in the same deployment')
        source = remote(serving, 'backup-source', ip=args['ip'])
        args['serving_backup'] = source['bucket']
    if action == 'deploy' and new['sha256'] != args['expected']:
        # Don't retire our only working installation without a rollback source.
        releases.verify_object(bucket, selected['active'])
    if action in ('restore', 'reconcile'):
        new = selected['active']
    elif action == 'rollback':
        new = selected['previous']
        if not new:
            raise ValueError('No previous verified release')
    if action in ('deploy', 'restore'):
        # A warm VM can reuse an installation even if storage has lost it.
        # Keep emergency rollback/reconciliation usable from a local cache.
        releases.verify_object(bucket, new)
    if new:
        args.update(uri=new['uri'], digest=new['sha256'])
    result = remote(target, action, **args)
    if action not in (*CANDIDATE_ACTIONS, 'reconcile'):
        # Only a verified switch on the service IP holder can advance intent.
        # A lost SSH response must never be interpreted as success.
        try:
            releases.publish(bucket, target['project'], result.pop('ip'),
                             result.pop('artifact'), selected, generation)
        except Exception as error:
            raise RuntimeError('VM verified but publication uncertain. Check status before retrying.') from error
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['status', 'publish', 'deploy', 'rollback', 'bootstrap', 'recover', 'reconcile', *CANDIDATE_ACTIONS])
    parser.add_argument('--target', required=True, type=Path)
    parser.add_argument('--serving-target', type=Path, help='Current service IP holder for candidate checks')
    parser.add_argument('--dry-run', action='store_true')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--revision')
    source.add_argument('--artifact', help='Existing gs://.../app.tar.gz#SHA256')
    args = parser.parse_args()
    target = json.loads(args.target.read_text())
    validate(target)
    if (args.action in CANDIDATE_ACTIONS) != bool(args.serving_target):
        parser.error('Supply --serving-target only and always for init-candidate and restore')
    serving = None
    if args.serving_target:
        serving = json.loads(args.serving_target.read_text())
        validate(serving)
    if (args.action == 'deploy') != bool(args.revision or args.artifact):
        parser.error('Only deploy requires --revision or --artifact')
    revision = None
    if args.revision:
        revision = subprocess.check_output(['git', 'rev-parse', '--verify', '--end-of-options',
                                            args.revision + '^{commit}'], cwd=ROOT, text=True).strip()
    if args.artifact:
        uri, digest = args.artifact.rsplit('#', 1)
        releases.artifact(target['bucket'], uri, digest)
    if args.dry_run:
        print(args.action, target['project'], target['zone'], target['instance'], target['id'],
              revision or args.artifact or '', flush=True)
        return
    # Even for mutations, verify the VM identity, bucket and dataset over SSH
    # before writing the storage lock or uploading a release.
    status = remote(target, 'status')
    bucket = releases.open_bucket(target['bucket'], target['project'])
    if args.action == 'status':
        record, _ = releases.read(bucket, target['project'], allow_missing=True)
        print(json.dumps(dict(status, intended=record), sort_keys=True))
        return

    with releases.exclusive(bucket):
        # Local pending state contains everything needed to undo an interrupted
        # activation, even if the release record is absent or unreadable.
        record, generation = None, 0
        if args.action != 'recover':
            record, generation = releases.read(bucket, target['project'],
                                               allow_missing=args.action == 'publish')
        new = None
        if args.action == 'deploy':
            if revision:
                with tempfile.TemporaryDirectory() as tmp:
                    uri, digest = revision_artifact(bucket, revision, Path(tmp))
            print('Artifact', uri + '#' + digest, flush=True)
            new = releases.artifact(target['bucket'], uri, digest)
        result = change(target, args.action, bucket, record, generation, new, serving=serving)
    print(json.dumps(result, sort_keys=True))
    receipt = args.target.with_name(args.target.name + '.active')
    with tempfile.NamedTemporaryFile(dir=receipt.parent, delete=False, mode='w') as out:
        json.dump(dict(instance=target['id'], state=result), out)
    os.replace(out.name, receipt)


if __name__ == '__main__':
    try:
        main()
    except SSHError as error:
        raise SystemExit(str(error)) from None
