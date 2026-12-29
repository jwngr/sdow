import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from infra.gcp import dataset_release as data, release_command as command


class DatasetReleaseTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(data.app, 'ROOT', root))
        self.enterContext(mock.patch.multiple(data.api, CONTROL=root, STATE=root / 'application.json',
                                             OVERRIDE=root / 'unit.d/sdow-release.conf'))
        self.probe = dict(source='A', target='B', path=[1, 2])
        self.target = dict(bucket='test-deploy', digests=dict(app='a'*64, graph='b'*64, metadata='c'*64),
                           probe=self.probe)
        self.request = dict(target=self.target, action='dataset-deploy', ip='192.0.2.1', expected='a'*64,
                            expected_selection=data.state(self.target), prefix='datasets/test', graph='e'*64, metadata='f'*64,
                            probe=dict(source='X', target='Y', path=[3, 4]))
        self.original = data.state(self.target)
        self.override = data.api.OVERRIDE.with_name('sdow-dataset.conf')
        self.new = root / 'datasets' / data.stage.identifier('e'*64, 'f'*64) / 'data'
        self.old = root / 'data'
        self.running = self.enterContext(mock.patch.object(data.api, 'running_dataset', side_effect=self.live))
        self.enterContext(mock.patch.object(command, 'inspect', return_value=dict(active='bootstrap')))
        self.ip = self.enterContext(mock.patch.object(command, 'serving_ip'))
        self.backup = self.enterContext(mock.patch.object(command, 'check_backup'))
        self.prepare = self.enterContext(mock.patch.object(data.stage, 'prepare'))
        self.preflight = self.enterContext(mock.patch.object(data.stage, 'preflight'))
        self.check = self.enterContext(mock.patch.object(data.stage, 'verify'))
        self.verify = self.enterContext(mock.patch.object(data.api, 'verify'))
        self.restart = self.enterContext(mock.patch.object(data.api, 'restart'))

    def live(self):
        if self.override.exists():
            return self.override.read_text().split('SDOW_DATA_DIR=')[1].strip()
        return str(self.old)

    def test_deploy_and_rollback_both_directions(self):
        result = command.run(self.request)
        self.assertEqual(result['running'], str(self.new))
        self.assertEqual(result['previous'], self.original['active'])
        self.ip.assert_called_once_with('192.0.2.1')
        self.backup.assert_called_once()
        self.preflight.assert_called_once_with(data.app.ROOT, self.new, self.request['probe'])
        self.restart.assert_called_once_with('bootstrap', self.request['probe'], self.new)
        self.assertFalse(data.api.STATE.exists())
        rollback = dict(self.request, action='dataset-rollback', expected_selection=data.state(self.target))
        self.assertEqual(command.run(rollback)['running'], str(self.old))
        self.assertFalse(self.override.exists())
        self.restart.assert_called_with('bootstrap', self.probe, self.old)
        self.assertEqual(command.run(dict(rollback, expected_selection=data.state(self.target))), result)
        self.assertEqual(self.prepare.call_count, 1)

    def test_rollback_rejects_changed_previous_with_same_active(self):
        command.run(self.request)
        observed = data.state(self.target)
        stale = dict(observed, previous=dict(observed['previous'], id='other'))
        with self.assertRaisesRegex(RuntimeError, 'selection changed'):
            command.run(dict(self.request, action='dataset-rollback', expected_selection=stale))
        self.assertEqual(data.state(self.target), observed)
        self.assertEqual(self.restart.call_count, 1)

    def test_rejects_stale_target_and_conflicting_operations(self):
        for changes in (dict(expected_selection={}), dict(expected='other')):
            with self.assertRaises(RuntimeError):
                command.run(dict(self.request, **changes))
        self.override.parent.mkdir()
        self.override.write_text('unknown')
        with self.assertRaisesRegex(RuntimeError, 'override'):
            command.run(self.request)
        self.override.unlink()
        (data.api.CONTROL / 'cutover-paused').touch()
        with self.assertRaisesRegex(RuntimeError, 'cutover'):
            command.run(self.request)
        self.restart.assert_not_called()
        self.prepare.assert_not_called()

    def test_failed_preflight_does_not_restart_or_change_selection(self):
        self.preflight.side_effect = RuntimeError('wrong probe')
        with self.assertRaisesRegex(RuntimeError, 'wrong probe'):
            command.run(self.request)
        self.restart.assert_not_called()
        self.assertFalse(self.override.exists())
        self.assertEqual(data.state(self.target), self.original)

    def test_failed_restart_automatically_restores_previous_probe(self):
        self.restart.side_effect = [RuntimeError('failed'), None]
        with self.assertRaisesRegex(RuntimeError, 'restored'):
            command.run(self.request)
        self.restart.assert_called_with('bootstrap', self.probe, self.old)
        self.assertFalse(self.override.exists())
        self.assertEqual(data.state(self.target), self.original)

    def test_interruption_blocks_other_switches_until_recovered(self):
        self.restart.side_effect = [KeyboardInterrupt(), None]
        with self.assertRaises(KeyboardInterrupt):
            command.run(self.request)
        self.assertIn('pending', command.run(dict(self.request, action='dataset-status')))
        for action in ('dataset-deploy', 'check-cutover', 'publish'):
            with self.assertRaisesRegex(RuntimeError, 'Interrupted dataset'):
                command.run(dict(self.request, action=action, expected_selection=data.state(self.target)))
        with self.assertRaisesRegex(RuntimeError, 'selection changed'):
            command.run(dict(self.request, action='dataset-recover'))
        restored = command.run(dict(self.request, action='dataset-recover', expected_selection=data.state(self.target)))
        self.assertEqual(restored, dict(self.original, running=str(self.old)))

    def test_app_rollback_checks_selected_dataset_probe(self):
        command.run(self.request)
        data.api.STATE.write_text(json.dumps(dict(active='bootstrap', probe=self.probe)))
        data.api.activate('bootstrap', self.probe, rollback=True)
        self.verify.assert_called_with('bootstrap', self.request['probe'])
