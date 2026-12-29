#!/usr/bin/env python3
"""Stop the old VM and move its reserved external IP to a ready candidate.

Run only after the history snapshot has been installed and the candidate has
been checked. Searches recorded after the snapshot are not transferred. Stop
the history writer before the final snapshot to avoid a gap. This command never
deletes a VM or disk.
"""
import argparse
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import sys

from google.api_core.exceptions import NotFound

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import deploy_gcp_app as deploy, release_record as releases


def call(args):
    result = subprocess.run(['gcloud', 'compute', *args, '--quiet'], capture_output=True, text=True, timeout=300)
    if result.returncode:
        raise RuntimeError('GCP operation failed or its outcome is unknown. Inspect both VMs before retrying.')
    return result.stdout


def instance(project, zone, name):
    return json.loads(call(['instances', 'describe', name, '--project=' + project, '--zone=' + zone, '--format=json']))


def address(project, region, name):
    return json.loads(call(['addresses', 'describe', name, '--project=' + project, '--region=' + region, '--format=json']))


def external_config(vm):
    interfaces = vm.get('networkInterfaces', [])
    if len(interfaces) != 1 or interfaces[0].get('name') != 'nic0':
        raise ValueError('Expected one network interface named nic0')
    configs = interfaces[0].get('accessConfigs', [])
    if len(configs) > 1:
        raise ValueError('Expected at most one external access configuration')
    if not configs:
        return None
    if configs[0].get('name') not in ('External NAT', 'external-nat') or not configs[0].get('natIP'):
        raise ValueError('Unexpected external access configuration')
    return configs[0]['natIP']


PAUSE_CHECK = r'''sudo sh -c 'set -e
test -f /var/lib/sdow-control/cutover-paused
test -f /etc/systemd/system/sdow-trial.service.d/sdow-cutover.conf
grep -Fxq "ConditionPathExists=!/var/lib/sdow-control/cutover-paused" /etc/systemd/system/sdow-trial.service.d/sdow-cutover.conf
test "$(systemctl show sdow-trial.service -p NeedDaemonReload --value)" = no
test "$(systemctl show sdow-trial.service -p LoadState --value)" = loaded
test "$(systemctl show sdow-trial.service -p ActiveState --value)" = inactive
test -s /var/lib/sdow/searches.sqlite
command -v fuser >/dev/null
if fuser -s /var/lib/sdow/searches.sqlite; then exit 1; else result=$?; test "$result" -eq 1; fi' '''


def verify_pause(target):
    try:
        deploy.run_ssh(target, PAUSE_CHECK, timeout=90)
    except RuntimeError:
        raise ValueError('Could not verify the persistent history pause') from None


def verify_release(target, vm, digest, paused, *, destination):
    if target['id'] != vm['id']:
        raise ValueError('Unexpected VM identity')
    if paused:
        verify_pause(target)
    release = deploy.remote(target, 'check-cutover', paused=paused, destination=destination)
    if release['sha256'] != digest:
        raise ValueError('Release mismatch on ' + target['instance'] + '. Refusing cutover.')
    return release['dataset']


def switch(project, zone, old_name, new_name, address_name, expected_ip, *, verify):
    for value in (project, old_name, new_name, address_name):
        if not re.fullmatch(r'[a-z][a-z0-9-]{0,61}[a-z0-9]', value):
            raise ValueError('Invalid project or resource name')
    if not re.fullmatch(r'[a-z]+-[a-z]+[0-9]-[a-z]', zone):
        raise ValueError('Invalid zone')
    if old_name == new_name:
        raise ValueError('Old and new VMs must be different')
    expected_ip = str(ipaddress.IPv4Address(expected_ip))
    region = zone.rsplit('-', 1)[0]
    reserved = address(project, region, address_name)
    if reserved.get('address') != expected_ip or reserved.get('addressType') != 'EXTERNAL':
        raise ValueError('Reserved address does not match the expected external IP')
    old = instance(project, zone, old_name)
    new = instance(project, zone, new_name)
    old_ip, new_ip = external_config(old), external_config(new)
    users = reserved.get('users', [])
    allowed = {old.get('selfLink'), new.get('selfLink')}
    if any(user not in allowed for user in users):
        raise ValueError('Reserved address is attached to another resource')
    if new.get('status') != 'RUNNING':
        raise ValueError('Candidate VM must be running and checked before switching')
    if new_ip == expected_ip:
        if old.get('status') != 'TERMINATED' or old_ip == expected_ip:
            raise ValueError('Unexpected VM state; inspect before proceeding')
        verify(old, new)
        return 'already switched'
    if old.get('status') not in ('RUNNING', 'TERMINATED'):
        raise ValueError('Old VM is in a transitional state; wait and rerun')
    if old.get('status') == 'RUNNING' and old_ip != expected_ip:
        raise ValueError('Running old VM does not hold the expected address')
    if old_ip not in (None, expected_ip):
        raise ValueError('Old VM has an unexpected external address')
    if users and old_ip != expected_ip:
        raise ValueError('Address ownership and VM state disagree; wait and rerun')
    if old.get('status') == 'TERMINATED':
        # A lost publication response may have left a newer release on disk.
        # An accepted history gap does not authorize discarding that release.
        raise ValueError('Old VM is stopped; inspect release and switch state before manual recovery')

    # Both checks precede even the first disruptive operation. The operator
    # holds the same bucket lock used by deploy, restore and rollback.
    verify(old, new)
    common = ['--project=' + project, '--zone=' + zone]
    print('Stopping old VM; requests may fail during the switch.', flush=True)
    call(['instances', 'stop', old_name, *common])
    old = instance(project, zone, old_name)
    if old.get('status') != 'TERMINATED':
        raise RuntimeError('Old VM has not stopped; wait and rerun')
    old_ip = external_config(old)
    if old_ip not in (None, expected_ip):
        raise RuntimeError('Old VM address changed while stopping; inspect and rerun')
    if old_ip == expected_ip:
        old_config = old['networkInterfaces'][0]['accessConfigs'][0]['name']
        call(['instances', 'delete-access-config', old_name, '--access-config-name=' + old_config, *common])
        if external_config(instance(project, zone, old_name)) is not None:
            raise RuntimeError('Old address is still attached; wait and rerun')
    candidate_id = new['id']
    new = instance(project, zone, new_name)
    if new['id'] != candidate_id or new['status'] != 'RUNNING':
        raise RuntimeError('Candidate changed during cutover')
    new_ip = external_config(new)
    if new_ip == expected_ip:
        return 'switched'
    if new_ip is not None:
        new_config = new['networkInterfaces'][0]['accessConfigs'][0]['name']
        call(['instances', 'delete-access-config', new_name, '--access-config-name=' + new_config, *common])
        if external_config(instance(project, zone, new_name)) is not None:
            raise RuntimeError('Candidate address is still attached; wait and rerun')
    reserved = address(project, region, address_name)
    if reserved.get('address') != expected_ip or reserved.get('users'):
        raise RuntimeError('Reserved address is not available; inspect and rerun')
    call(['instances', 'add-access-config', new_name, '--access-config-name=external-nat', '--address=' + expected_ip, *common])
    if external_config(instance(project, zone, new_name)) != expected_ip:
        raise RuntimeError('Candidate address was not confirmed; inspect and rerun')
    return 'switched'


def guarded_switch(args):
    old = json.loads(args.old_target.read_text())
    new = json.loads(args.new_target.read_text())
    for target, name in [(old, args.old), (new, args.new)]:
        deploy.validate(target)
        if (target['project'], target['zone'], target['instance'], target['bucket']) != (
                args.project, args.zone, name, old['bucket']):
            raise ValueError('Release targets must match the switch and share a deployment bucket')

    bucket = releases.open_bucket(old['bucket'], args.project)
    with releases.exclusive(bucket):
        record, _ = releases.read(bucket, args.project)
        if record['ip'] != args.expected_ip:
            raise ValueError('Release record belongs to another service IP')

        # Preparation may have happened days ago. Confirm that the next
        # replacement and rollback still have their off-disk recovery sources.
        for role in ('active', 'previous'):
            if role == 'previous' and record[role] is None:
                continue
            try:
                releases.verify_object(bucket, record[role])
            except NotFound:
                raise RuntimeError(f'Missing {role} release bundle. Refusing cutover.') from None

        def verify(source, candidate):
            digest = record['active']['sha256']
            after = verify_release(new, candidate, digest, args.writes_paused, destination=True)
            # A retained rollback VM may select a newer pair than its immutable bootstrap.
            expected = args.allow_dataset_change
            if expected and [after['graph'], after['metadata']] != expected:
                raise ValueError('Candidate differs from the explicitly requested dataset.')
            if source['status'] == 'RUNNING':
                before = verify_release(old, source, digest, args.writes_paused, destination=False)
                if not expected and any(before[k] != after[k] for k in ('graph', 'metadata')):
                    raise ValueError('Selected datasets differ. Prepare the candidate with the active dataset.')

        return switch(args.project, args.zone, args.old, args.new, args.address,
                      args.expected_ip, verify=verify)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project', required=True)
    p.add_argument('--zone', required=True)
    p.add_argument('--old', required=True)
    p.add_argument('--new', required=True)
    p.add_argument('--address', required=True, help='name of the reserved regional external IP')
    p.add_argument('--expected-ip', required=True)
    p.add_argument('--candidate-checked', action='store_true', required=True,
                   help='confirm that the snapshot was installed and candidate health and TLS were checked')
    p.add_argument('--allow-dataset-change', nargs=2, metavar=('GRAPH_SHA256', 'METADATA_SHA256'),
                   help='intentionally switch to this exact pair of uncompressed destination digests')
    history = p.add_mutually_exclusive_group(required=True)
    history.add_argument('--accept-history-gap', action='store_true',
                         help='accept loss of searches written after the snapshot')
    history.add_argument('--writes-paused', action='store_true',
                         help='verify the persistent pause on both VMs before moving the IP')
    p.add_argument('--old-target', required=True, type=Path, help='Private release target for the old VM')
    p.add_argument('--new-target', required=True, type=Path, help='Private release target for the candidate')
    args = p.parse_args()
    try:
        print(guarded_switch(args))
    except (OSError, subprocess.SubprocessError):
        print('VM switch: command failed. Inspect both VMs before retrying.', file=sys.stderr)
        return 1
    except (ValueError, RuntimeError) as exc:
        print('VM switch: ' + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
