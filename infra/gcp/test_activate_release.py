import tempfile
import unittest
from pathlib import Path
from unittest import mock

from infra.gcp import activate_release as api

A, B = 'a' * 64, 'b' * 64


class ActivationTest(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(temp)
        self.enterContext(mock.patch.multiple(api, UNIT=root / 'unit', CONTROL=root,
                                             STATE=root / 'state', OVERRIDE=root / 'api.d/release.conf'))
        api.UNIT.write_text('ExecStart=/opt/sdow/venv/bin/gunicorn server --threads 2\n')
        self.enterContext(mock.patch.object(api.app, 'installed', side_effect=lambda name: root / name))
        self.enterContext(mock.patch.object(api.subprocess, 'run'))
        self.verify = self.enterContext(mock.patch.object(api, 'verify'))

    def test_switch_and_restore_bootstrap(self):
        api.activate(A, {})
        self.assertIn(f'{A}/venv/bin/gunicorn server --threads 2', api.OVERRIDE.read_text())
        api.activate(B, {})
        self.assertEqual(api.state(), {'active': B, 'previous': A, 'probe': {}})
        api.activate(api.state()['previous'], {})
        self.assertEqual(api.state()['active'], A)
        api.activate(api.BOOTSTRAP, {})
        self.assertFalse(api.OVERRIDE.exists())

    def test_failed_search_restores_old_service(self):
        api.activate(A, {})
        self.verify.side_effect = [None, RuntimeError, None]
        with self.assertRaisesRegex(RuntimeError, 'restored and verified'):
            api.activate(B, {})
        self.assertEqual(api.state()['active'], A)
        self.assertEqual(api.OVERRIDE.read_text(), api.override(A))

    def test_recover_after_interruption_or_failed_rollback(self):
        for failure in (KeyboardInterrupt, RuntimeError):
            self.verify.side_effect = [None, failure, failure]
            with self.assertRaises((KeyboardInterrupt, RuntimeError)):
                api.activate(B, {})
            self.assertIn('pending', api.state())
            with self.assertRaisesRegex(RuntimeError, 'Interrupted'):
                api.activate(A, {})
            self.verify.side_effect = None
            api.recover()
            self.assertFalse(api.OVERRIDE.exists())
            self.assertNotIn('pending', api.state())

    def test_pause_and_unknown_configuration(self):
        pause = api.CONTROL / 'cutover-paused'
        pause.touch()
        with self.assertRaisesRegex(RuntimeError, 'cutover'):
            api.activate(A, {})
        pause.unlink()
        api.atomic(api.OVERRIDE, 'unknown')
        with self.assertRaisesRegex(RuntimeError, 'differs'):
            api.activate(A, {})
        api.subprocess.run.assert_not_called()

    def test_bad_probe_cannot_start_activation(self):
        self.verify.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            api.activate(A, {})
        self.assertFalse(api.STATE.exists())
        api.subprocess.run.assert_not_called()

    def test_rollback_does_not_require_healthy_active_release(self):
        api.activate(A, {})
        api.app.installed.side_effect = FileNotFoundError
        self.verify.reset_mock()
        api.activate(api.BOOTSTRAP, {'invalid': True}, rollback=True)
        self.verify.assert_called_once_with(api.BOOTSTRAP, {})
