import copy
import unittest
from unittest import mock

from scripts import switch_gcp_vm as switch


class FakeCompute:
    def __init__(self):
        self.old = {'status': 'RUNNING', 'selfLink': 'old-link', 'networkInterfaces': [{'name': 'nic0', 'accessConfigs': [{'name': 'External NAT', 'natIP': '192.0.2.10'}]}]}
        self.new = {'status': 'RUNNING', 'selfLink': 'new-link', 'networkInterfaces': [{'name': 'nic0', 'accessConfigs': [{'name': 'external-nat', 'natIP': '192.0.2.20'}]}]}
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
        return switch.switch('project-one', 'us-central1-c', 'old-vm', 'new-vm', 'reserved-ip', '192.0.2.10')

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
                    self.assertIn(self.run_switch(), ('switched', 'already switched'))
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

    def test_cli_accepts_explicitly_paused_writes(self):
        args = ['switch', '--project', 'project-one', '--zone', 'us-central1-c',
                '--old', 'old-vm', '--new', 'new-vm', '--address', 'reserved-ip',
                '--expected-ip', '192.0.2.10', '--candidate-checked', '--writes-paused']
        with mock.patch('sys.argv', args):
            self.assertEqual(switch.main(), 0)
        self.assertEqual(self.cloud.old['status'], 'TERMINATED')


if __name__ == '__main__':
    unittest.main()
