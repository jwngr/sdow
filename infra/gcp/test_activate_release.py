import io
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from infra.gcp import activate_release as api

A, B = 'a' * 64, 'b' * 64


class VerificationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(api, 'loaded_unit', return_value={'Environment': 'SDOW_DATA_DIR=/opt/sdow/data'}))
        self.running = self.enterContext(mock.patch.object(api, 'running_dataset', return_value='/opt/sdow/data'))
        self.supported = True
        self.probe = dict(source='A', target='B', path=[1, 2])
        self.enterContext(mock.patch.object(api, 'directory', return_value=self.root))
        self.enterContext(mock.patch.object(api, 'Path'))
        api.Path.return_value.resolve.return_value = self.root
        self.enterContext(mock.patch.object(api.subprocess, 'check_output', return_value='123'))
        self.urlopen = self.enterContext(mock.patch.object(api.urllib.request, 'urlopen'))
        self.history = self.root / 'searches.sqlite'
        self.enterContext(mock.patch.object(api, 'HISTORY', self.history))
        with closing(sqlite3.connect(self.history)) as db, db:
            db.execute('CREATE TABLE searches (source_id INTEGER, target_id INTEGER)')

    def responses(self, history):
        ready = io.BytesIO()
        ready.status = 200
        ready.headers = {api.HISTORY_PROBE_HEADER: 'supported'} if self.supported else {}
        search = io.BytesIO(b'{"paths": [[1,2]]}')
        search.headers = {} if history is None else {api.HISTORY_PROBE_HEADER: history}
        self.urlopen.side_effect = [ready, search]

    def test_accepts_confirmed_history_write_from_probe(self):
        self.responses('written')
        api.verify(A, self.probe)
        request = self.urlopen.call_args.args[0]
        self.assertEqual(request.headers[api.HISTORY_PROBE_HEADER.capitalize()], '1')

    def test_same_search_cannot_mask_an_unexpected_running_dataset(self):
        self.responses('written')
        self.running.return_value = '/opt/sdow/data'
        with self.assertRaisesRegex(RuntimeError, 'Unexpected running dataset'):
            api.verify(A, self.probe, self.root / 'managed')
        self.assertEqual(self.urlopen.call_count, 1)

    def insert_row_during_probe(self, acknowledgment):
        self.responses(acknowledgment)
        responses = self.urlopen.side_effect

        def search(request, **kwargs):
            if not isinstance(request, str):
                with closing(sqlite3.connect(self.history)) as db, db:
                    db.execute('INSERT INTO searches VALUES (1, 2)')
            return next(responses)

        self.urlopen.side_effect = search

    def test_parallel_search_cannot_satisfy_a_failed_or_missing_acknowledgment(self):
        for acknowledgment in ('failed', None):
            with self.subTest(acknowledgment=acknowledgment):
                # A different request for the same pair commits while the probe runs.
                self.insert_row_during_probe(acknowledgment)
                with self.assertRaisesRegex(RuntimeError, 'Search history write failed'):
                    api.verify(A, self.probe)

    def test_legacy_bundle_requires_a_new_same_pair_row_without_response_header(self):
        self.supported = False
        self.insert_row_during_probe(None)
        api.verify(api.BOOTSTRAP, self.probe)
        self.responses(None)
        with self.assertRaisesRegex(RuntimeError, 'Search history write failed'):
            api.verify(api.BOOTSTRAP, self.probe)


class ActivationTest(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(temp)
        self.enterContext(mock.patch.multiple(api, UNIT=root / 'unit', CONTROL=root,
                                             STATE=root / 'state', OVERRIDE=root / 'api.d/release.conf'))
        api.UNIT.write_text('ExecStart=/opt/sdow/venv/bin/gunicorn server --threads 2\n')
        self.enterContext(mock.patch.object(api.app, 'installed', side_effect=lambda name: root / name))
        self.enterContext(mock.patch.object(api.subprocess, 'run'))
        self.unit = self.enterContext(mock.patch.object(api, 'loaded_unit', return_value={'Environment': 'SDOW_DATA_DIR=/opt/sdow/data'}))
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

    def test_conflicting_dataset_drop_in_blocks_restart(self):
        self.unit.return_value = {'Environment': 'SDOW_DATA_DIR=/wrong'}
        with self.assertRaisesRegex(RuntimeError, 'Rollback unverified'):
            api.activate(A, {}, rollback=True)
        self.assertIn('pending', api.state())
        self.assertTrue(all(call.args[0] == ['systemctl', 'daemon-reload']
                            for call in api.subprocess.run.call_args_list))
        self.unit.return_value = {'Environment': 'SDOW_DATA_DIR=/opt/sdow/data'}
        api.recover()
        self.assertNotIn('pending', api.state())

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
        self.verify.assert_called_once_with(api.BOOTSTRAP, {}, api.app.ROOT / 'data')
