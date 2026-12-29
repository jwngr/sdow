import contextlib
import copy
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from google.api_core.exceptions import NotFound

from scripts import switch_gcp_vm as switch


class FakeCompute:
    def __init__(self):
        self.old = {'id': '1', 'status': 'RUNNING', 'selfLink': 'old-link', 'networkInterfaces': [{'name': 'nic0', 'accessConfigs': [{'name': 'External NAT', 'natIP': '192.0.2.10'}]}]}
        self.new = {'id': '2', 'status': 'RUNNING', 'selfLink': 'new-link', 'networkInterfaces': [{'name': 'nic0', 'accessConfigs': [{'name': 'external-nat', 'natIP': '192.0.2.20'}]}]}
        self.reserved = {'address': '192.0.2.10', 'addressType': 'EXTERNAL', 'users': ['old-link']}
        self.ops = []
        self.fail_after = None

    @staticmethod
    def assert_config_name(args, configs):
        if not configs or '--access-config-name=' + configs[0]['name'] not in args:
            raise AssertionError('delete must use the actual access configuration name')

    def get_instance(self, project, zone, name):
        return copy.deepcopy(self.old if name == 'old-vm' else self.new)

    def get_address(self, project, region, name):
        return copy.deepcopy(self.reserved)

    def call(self, args):
        operation, name = args[1], args[2]
        self.ops.append(operation + ':' + name)
        vm = self.old if name == 'old-vm' else self.new
        cfg = vm['networkInterfaces'][0]
        if operation == 'stop':
            vm['status'] = 'TERMINATED'
        elif operation == 'delete-access-config':
            current = cfg.get('accessConfigs', [])
            self.assert_config_name(args, current)
            current = cfg.pop('accessConfigs', [])
            if current and current[0]['natIP'] == self.reserved['address']:
                self.reserved['users'] = []
        elif operation == 'add-access-config':
            cfg['accessConfigs'] = [{'name': 'external-nat', 'natIP': self.reserved['address']}]
            self.reserved['users'] = ['new-link']
        else:
            raise AssertionError(args)
        if self.fail_after == operation:
            self.fail_after = None
            raise RuntimeError('lost response')
        return ''


class SwitchTest(unittest.TestCase):
    def setUp(self):
        self.cloud = FakeCompute()
        for name, value in [('instance', self.cloud.get_instance), ('address', self.cloud.get_address), ('call', self.cloud.call)]:
            patch = mock.patch.object(switch, name, side_effect=value)
            patch.start()
            self.addCleanup(patch.stop)

    def run_switch(self):
        return switch.switch('project-one', 'us-central1-c', 'old-vm', 'new-vm', 'reserved-ip', '192.0.2.10',
                             verify=mock.Mock())

    def test_moves_ip_after_stopping_old_and_is_idempotent(self):
        self.assertEqual(self.run_switch(), 'switched')
        self.assertEqual(self.cloud.ops, ['stop:old-vm', 'delete-access-config:old-vm', 'delete-access-config:new-vm', 'add-access-config:new-vm'])
        self.assertEqual(self.run_switch(), 'already switched')
        self.assertEqual(len(self.cloud.ops), 4)

    def test_candidate_can_also_use_default_access_config_name(self):
        self.cloud.new['networkInterfaces'][0]['accessConfigs'][0]['name'] = 'External NAT'
        self.assertEqual(self.run_switch(), 'switched')
        self.assertEqual(self.run_switch(), 'already switched')

    def test_unknown_config_is_rejected_before_mutation(self):
        self.cloud.old['networkInterfaces'][0]['accessConfigs'][0]['name'] = 'other'
        with self.assertRaisesRegex(ValueError, 'Unexpected external access configuration'):
            self.run_switch()
        self.assertEqual(self.cloud.ops, [])

    def test_lost_response_can_be_reconciled_without_repeating_completed_step(self):
        for failure in ('stop', 'delete-access-config', 'add-access-config'):
            with self.subTest(failure=failure):
                self.cloud = FakeCompute()
                self.cloud.fail_after = failure
                # Existing mocks close over the current self.cloud methods only
                # at setUp, so create a fresh set for each failure scenario.
                with mock.patch.object(switch, 'instance', side_effect=self.cloud.get_instance), \
                     mock.patch.object(switch, 'address', side_effect=self.cloud.get_address), \
                     mock.patch.object(switch, 'call', side_effect=self.cloud.call):
                    with self.assertRaisesRegex(RuntimeError, 'lost response'):
                        self.run_switch()
                    if failure == 'add-access-config':
                        self.assertEqual(self.run_switch(), 'already switched')
                    else:
                        with self.assertRaisesRegex(ValueError, 'manual recovery'):
                            self.run_switch()
                        continue
                    self.assertEqual(self.cloud.old['status'], 'TERMINATED')
                    self.assertEqual(switch.external_config(self.cloud.new), '192.0.2.10')

    def test_refuses_wrong_address_or_unready_candidate_before_mutating(self):
        self.cloud.reserved['address'] = '192.0.2.99'
        with self.assertRaisesRegex(ValueError, 'does not match'):
            self.run_switch()
        self.assertEqual(self.cloud.ops, [])
        self.cloud.reserved['address'] = '192.0.2.10'
        self.cloud.new['status'] = 'TERMINATED'
        with self.assertRaisesRegex(ValueError, 'Candidate'):
            self.run_switch()
        self.assertEqual(self.cloud.ops, [])

    def test_refuses_address_used_by_other_resource(self):
        self.cloud.reserved['users'] = ['someone-else']
        with self.assertRaisesRegex(ValueError, 'another resource'):
            self.run_switch()
        self.assertEqual(self.cloud.ops, [])

    def target(self, name, instance_id):
        return dict(project='project-one', zone='us-central1-c', instance=name,
                    bucket='test-apps', id=instance_id, user='operator', key='/key', hosts='/hosts',
                    digests=dict(app='a'*64, graph='b'*64, metadata='c'*64),
                    probe=dict(source='A', target='C', path=[1, 2, 3]))

    def cli(self, paused=True, object_error=None, allow_change=None):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, number in [('old-vm', '1'), ('new-vm', '2')]:
            (folder / name).write_text(json.dumps(self.target(name, number)))
        args = ['switch', '--project', 'project-one', '--zone', 'us-central1-c',
                '--old', 'old-vm', '--new', 'new-vm', '--address', 'reserved-ip',
                '--expected-ip', '192.0.2.10', '--candidate-checked',
                '--writes-paused' if paused else '--accept-history-gap',
                '--old-target', str(folder / 'old-vm'), '--new-target', str(folder / 'new-vm')]
        if allow_change:
            args.extend(['--allow-dataset-change', *allow_change])
        record = dict(ip='192.0.2.10', active=dict(sha256='a'*64), previous=dict(sha256='c'*64))
        with mock.patch('sys.argv', args), mock.patch.object(switch.releases, 'open_bucket'), \
                mock.patch.object(switch.releases, 'exclusive'), \
                mock.patch.object(switch.releases, 'verify_object', side_effect=object_error), \
                mock.patch.object(switch.releases, 'read', return_value=(record, 1)):
            return switch.main()

    def test_cli_checks_both_pauses_and_releases(self):
        with mock.patch.object(switch, 'verify_pause') as verify, \
                mock.patch.object(switch.deploy, 'remote', return_value=dict(
                    sha256='a'*64, dataset=dict(id='bootstrap', graph='b'*64, metadata='c'*64))) as remote:
            self.assertEqual(self.cli(), 0)
        self.assertEqual([call.args[0]['id'] for call in verify.call_args_list], ['2', '1'])
        self.assertEqual([call.kwargs['destination'] for call in remote.call_args_list], [True, False])
        self.assertEqual(self.cloud.old['status'], 'TERMINATED')

    def test_stale_dataset_blocks_cutover_before_stopping_vm(self):
        candidate = dict(id='bootstrap', graph='a'*64, metadata='b'*64)
        live = dict(id='c'*64, graph='a'*64, metadata='d'*64)
        with mock.patch.object(switch.deploy, 'remote', side_effect=[
                dict(sha256='a'*64, dataset=item) for item in (candidate, live)]):
            self.assertEqual(self.cli(paused=False), 1)
        self.assertEqual(self.cloud.ops, [])

    def test_bootstrap_rollback_requires_explicit_change_to_pinned_candidate(self):
        candidate = dict(id='bootstrap', graph='b'*64, metadata='c'*64)
        restored = dict(candidate, graph='d'*64)
        pins = [candidate['graph'], candidate['metadata']]
        for allow, destination, expected in [(None, candidate, 1), (pins, dict(candidate, metadata='e'*64), 1),
                                             (pins, candidate, 0)]:
            with self.subTest(allow=allow, destination=destination), mock.patch.object(switch, 'verify_pause'), \
                    mock.patch.object(switch.deploy, 'remote', side_effect=[
                        dict(sha256='a'*64, dataset=item) for item in (destination, restored)]):
                self.assertEqual(self.cli(allow_change=allow), expected)
                if expected:
                    self.assertEqual(self.cloud.ops, [])

    def test_reverse_cutover_can_pin_retained_managed_pair(self):
        retained = dict(id='a'*64, graph='d'*64, metadata='e'*64)
        live = dict(id='bootstrap', graph='f'*64, metadata='b'*64)
        for pins, expected in [(['b'*64, 'c'*64], 1), (['d'*64, 'e'*64], 0)]:
            with self.subTest(pins=pins), mock.patch.object(switch, 'verify_pause'), \
                    mock.patch.object(switch.deploy, 'remote', side_effect=[
                        dict(sha256='a'*64, dataset=item) for item in (retained, live)]):
                self.assertEqual(self.cli(allow_change=pins), expected)
                if expected:
                    self.assertEqual(self.cloud.ops, [])

    def test_missing_release_object_blocks_cutover_without_disclosing_storage_path(self):
        for index, role in enumerate(('active', 'previous')):
            missing = NotFound('gs://private-bucket/private-path/app.tar.gz')
            with self.subTest(role=role), contextlib.redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(self.cli(object_error=[None] * index + [missing]), 1)
                self.assertEqual(errors.getvalue(), f'VM switch: Missing {role} release bundle. Refusing cutover.\n')
                self.assertEqual(self.cloud.ops, [])

    def test_stale_candidate_or_source_blocks_even_lossy_switch(self):
        for paused in (False, True):
            for results in (['b'], ['a', 'b']):
                with self.subTest(paused=paused, results=results), \
                        mock.patch.object(switch, 'verify_pause'), \
                        mock.patch.object(switch.deploy, 'remote',
                                          side_effect=[dict(sha256=d*64, dataset={'id': 'bootstrap'}) for d in results]):
                    self.assertEqual(self.cli(paused), 1)
                    self.assertEqual(self.cloud.ops, [])

    def test_already_switched_still_checks_the_candidate(self):
        self.run_switch()
        with mock.patch.object(switch.deploy, 'remote', return_value=dict(sha256='b'*64)):
            self.assertEqual(self.cli(paused=False), 1)
        self.assertEqual(len(self.cloud.ops), 4)

    def test_ssh_subprocess_failure_never_prints_argv_or_moves_ip(self):
        for failure in (subprocess.CalledProcessError(1, ['ssh', 'private-marker']),
                        subprocess.TimeoutExpired(['ssh', 'private-marker'], 90)):
            with mock.patch.object(switch.deploy, 'remote', side_effect=failure), \
                    contextlib.redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(self.cli(paused=False), 1)
                self.assertNotIn('private-marker', errors.getvalue())
                self.assertEqual(self.cloud.ops, [])

    def test_failed_pause_check_prevents_mutation(self):
        with mock.patch.object(switch, 'verify_pause', side_effect=ValueError('pause')):
            self.assertEqual(self.cli(), 1)
        self.assertEqual(self.cloud.ops, [])

    def test_stopped_old_vm_requires_manual_recovery_when_pause_cannot_be_checked(self):
        self.cloud.old['status'] = 'TERMINATED'
        with self.assertRaisesRegex(ValueError, 'manual recovery'):
            switch.switch('project-one', 'us-central1-c', 'old-vm', 'new-vm',
                          'reserved-ip', '192.0.2.10', verify=mock.Mock())
        self.assertEqual(self.cloud.ops, [])

    def test_pause_verification_fails_closed(self):
        failed = mock.Mock(returncode=1)
        with mock.patch.object(switch.subprocess, 'run', return_value=failed) as run:
            with self.assertRaisesRegex(ValueError, 'persistent history pause'):
                switch.verify_pause(self.target('old-vm', '1'))
        self.assertIn('--tunnel-through-iap', run.call_args.args[0])
        self.assertIn('--ssh-flag=-i/key', run.call_args.args[0])
        self.assertIn('cutover-paused', run.call_args.args[0][-1])

    def test_pause_check_requires_loaded_gate_and_idle_writer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker, dropin, database = root / 'paused', root / 'cutover.conf', root / 'history.sqlite'
            marker.touch()
            dropin.write_text('[Unit]\nConditionPathExists=!' + str(marker) + '\n')
            database.write_bytes(b'test')
            commands = {
                'sudo': '#!/bin/sh\nexec "$@"\n',
                'fuser': '#!/bin/sh\nexit "${TEST_FUSER:-1}"\n',
                'systemctl': '#!/bin/sh\ncase "$*" in\n'
                             '*NeedDaemonReload*) echo "${TEST_RELOAD:-no}";;\n'
                             '*LoadState*) echo loaded;;\n'
                             '*ActiveState*) echo "${TEST_ACTIVE:-inactive}";;\n'
                             '*) exit 2;;\nesac\n',
            }
            for name, text in commands.items():
                command = root / name
                command.write_text(text)
                command.chmod(0o755)
            check = (switch.PAUSE_CHECK
                     .replace('/var/lib/sdow-control/cutover-paused', str(marker))
                     .replace('/etc/systemd/system/sdow-trial.service.d/sdow-cutover.conf', str(dropin))
                     .replace('/var/lib/sdow/searches.sqlite', str(database)))
            env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ['PATH'])
            def check_status(**overrides):
                return subprocess.run(check, shell=True, env={**env, **overrides},
                                      capture_output=True, text=True).returncode
            self.assertEqual(check_status(), 0)
            self.assertNotEqual(check_status(TEST_ACTIVE='active'), 0)
            self.assertNotEqual(check_status(TEST_RELOAD='yes'), 0)
            self.assertNotEqual(check_status(TEST_FUSER='0'), 0)
            self.assertNotEqual(check_status(TEST_FUSER='2'), 0)
            marker.unlink()
            self.assertNotEqual(check_status(), 0)


if __name__ == '__main__':
    unittest.main()
