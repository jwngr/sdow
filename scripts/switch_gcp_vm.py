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
import re
import subprocess
import sys


def call(args):
    result = subprocess.run(['gcloud', 'compute', *args, '--quiet'], capture_output=True, text=True, timeout=300)
    if result.returncode:
        raise RuntimeError('GCP operation failed or its outcome is unknown; inspect both VMs and rerun: ' + result.stderr.strip()[-400:])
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


def verify_pause(project, zone, instance_name, ssh_user, ssh_key_file):
    if not re.fullmatch(r'[a-z_][a-z0-9_-]*', ssh_user):
        raise ValueError('Invalid SSH user')
    command = ['gcloud', 'compute', 'ssh', ssh_user + '@' + instance_name,
               '--project=' + project, '--zone=' + zone, '--tunnel-through-iap', '--quiet']
    if ssh_key_file:
        command.append('--ssh-key-file=' + ssh_key_file)
    command.extend(['--command', PAUSE_CHECK])
    result = subprocess.run(command, capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise ValueError('Could not verify the persistent history pause on the old VM')


def switch(project, zone, old_name, new_name, address_name, expected_ip, pause_verifier=None):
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
        return 'already switched'
    if old.get('status') not in ('RUNNING', 'TERMINATED'):
        raise ValueError('Old VM is in a transitional state; wait and rerun')
    if old.get('status') == 'RUNNING' and old_ip != expected_ip:
        raise ValueError('Running old VM does not hold the expected address')
    if old_ip not in (None, expected_ip):
        raise ValueError('Old VM has an unexpected external address')
    if users and old_ip != expected_ip:
        raise ValueError('Address ownership and VM state disagree; wait and rerun')
    if pause_verifier and old.get('status') == 'TERMINATED':
        raise ValueError('Old VM is stopped; inspect the pause and switch state before manual recovery')

    common = ['--project=' + project, '--zone=' + zone]
    if old.get('status') == 'RUNNING':
        if pause_verifier:
            pause_verifier(project, zone, old_name)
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
    new = instance(project, zone, new_name)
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
    history = p.add_mutually_exclusive_group(required=True)
    history.add_argument('--accept-history-gap', action='store_true',
                         help='accept loss of searches written after the snapshot')
    history.add_argument('--writes-paused', action='store_true',
                         help='verify the persistent pause on the old VM before moving the IP')
    p.add_argument('--ssh-user', default='sdowadmin', help='administrator used to verify the history pause')
    p.add_argument('--ssh-key-file', default='', help='private SSH key for IAP access, if not using the gcloud default')
    args = p.parse_args()
    try:
        verifier = (lambda project, zone, name: verify_pause(project, zone, name, args.ssh_user, args.ssh_key_file)) if args.writes_paused else None
        print(switch(args.project, args.zone, args.old, args.new, args.address, args.expected_ip, verifier))
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print('VM switch: ' + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
