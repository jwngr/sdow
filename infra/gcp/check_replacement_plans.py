#!/usr/bin/env python3
"""Check VM actions in verbose JSON output from the mocked Terraform test."""
import json
import sys


def main():
    expected = {
        'unchanged': {'candidate': ['no-op']},
        'changed_hostname': {'candidate': ['delete', 'create']},
        'changed_backup': {'candidate': ['delete', 'create']},
        'changed_worker_mode': {'candidate': ['delete', 'create']},
        'changed_gunicorn_threads': {'candidate': ['delete', 'create']},
        'changed_machine': {'candidate': ['delete', 'create']},
        'changed_app': {'candidate': ['delete', 'create']},
        'changed_ssh_key': {'candidate': ['delete', 'create']},
        'grant_cutover_access': {'candidate': ['no-op']},
        'revoke_cutover_access': {'candidate': ['no-op']},
        'uniform_grant_cutover_access': {'candidate': ['no-op']},
        'shared_transfer_bucket': {'candidate': ['no-op']},
        'separate_fine_grained_transfer_bucket': {'candidate': ['no-op']},
        'new_candidate': {'candidate': ['no-op'], 'candidate-2': ['create']},
        'changed_shared_config_and_new_candidate': {
            'candidate': ['delete', 'create'], 'candidate-2': ['create']},
    }
    seen = set()
    for line in sys.stdin:
        event = json.loads(line)
        if event.get('type') != 'test_plan':
            continue
        scenario = event.get('@testrun')
        if scenario not in expected:
            continue
        actual = {change['index']: change['change']['actions']
                  for change in event['test_plan']['resource_changes']
                  if change['type'] == 'google_compute_instance' and change['name'] == 'app'}
        if actual != expected[scenario]:
            raise ValueError(f'{scenario}: expected {expected[scenario]}, got {actual}')
        if scenario in ('grant_cutover_access', 'revoke_cutover_access'):
            changes = {change['address']: change['change']['actions']
                       for change in event['test_plan']['resource_changes']
                       if change['change']['actions'] != ['no-op']}
            action = ['create'] if scenario == 'grant_cutover_access' else ['delete']
            wanted = {'google_storage_bucket_iam_member.cutover_reader[0]': action,
                      'google_storage_bucket_iam_member.cutover_metadata[0]': action}
            if changes != wanted:
                raise ValueError(f'{scenario}: expected only {wanted}, got {changes}')
        if scenario == 'uniform_grant_cutover_access':
            changes = {change['address']: change['change']['actions']
                       for change in event['test_plan']['resource_changes']
                       if change['change']['actions'] != ['no-op']}
            wanted = {'google_storage_bucket_iam_member.cutover_reader[0]': ['create'],
                      'google_storage_bucket_iam_member.cutover_metadata[0]': ['create'],
                      'google_storage_bucket_iam_member.cutover_writer[0]': ['create']}
            if changes != wanted:
                raise ValueError(f'{scenario}: expected only {wanted}, got {changes}')
        seen.add(scenario)
    if seen != set(expected):
        raise ValueError(f'Missing Terraform plan scenarios: {sorted(set(expected) - seen)}')
    print(f'Verified replacement actions for {len(seen)} mocked Terraform plans')


if __name__ == '__main__':
    main()
