import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from scripts import deploy_gcp_dataset as cli


class DatasetCLITest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = dict(project='example', instance='example-api', zone='us-central1-c',
                           id='123', user='operator', bucket='example-apps', key='key', hosts='hosts',
                           digests=dict(app='a'*64, graph='b'*64, metadata='c'*64),
                           probe=dict(source='A', target='B', path=[1, 2]))
        self.path = root / 'target.json'
        self.path.write_text(json.dumps(self.target))
        self.selection = dict(active={'id': 'old'}, previous={'id': 'prior'})
        self.status = dict(self.selection, running='/data')
        self.record = {'ip': '192.0.2.1', 'active': {'sha256': 'd'*64}}
        self.remote = self.enterContext(mock.patch.object(cli, 'remote', side_effect=[self.status, {'ok': True}]))
        self.open = self.enterContext(mock.patch.object(cli.releases, 'open_bucket'))
        self.lock = self.enterContext(mock.patch.object(cli.releases, 'exclusive', return_value=contextlib.nullcontext()))
        self.read = self.enterContext(mock.patch.object(cli.releases, 'read', return_value=(self.record, 1)))
        self.enterContext(mock.patch('builtins.print'))

    def run_cli(self, action, *options):
        with mock.patch('sys.argv', ['dataset', action, '--target', str(self.path), *options]):
            cli.main()

    def test_status_needs_no_bucket(self):
        self.run_cli('status')
        self.remote.assert_called_once_with(self.target, 'dataset-status')
        self.open.assert_not_called()

    def test_deploy_passes_preconditions_and_probe(self):
        self.run_cli('deploy', '--prefix', 'datasets/test', '--graph-sha256', 'e'*64,
                     '--metadata-sha256', 'f'*64)
        self.assertEqual(self.remote.call_args_list, [mock.call(self.target, 'dataset-status'),
            mock.call(self.target, 'dataset-deploy', ip='192.0.2.1', expected='d'*64,
                      expected_selection=self.selection, prefix='datasets/test', graph='e'*64,
                      metadata='f'*64, probe=self.target['probe'])])
        self.read.assert_called_once_with(self.open.return_value, 'example')

    def test_rollback_and_recover(self):
        for action in ('rollback', 'recover'):
            with self.subTest(action=action):
                self.remote.reset_mock(side_effect=True)
                self.remote.side_effect = [self.status, {'ok': True}]
                self.run_cli(action)
                kwargs = dict(ip='192.0.2.1', expected='d'*64)
                kwargs['expected_selection'] = self.selection
                self.remote.assert_called_with(self.target, 'dataset-' + action, **kwargs)

    def test_failed_preflight_never_opens_bucket(self):
        self.remote.side_effect = ValueError('wrong host')
        with self.assertRaises(ValueError):
            self.run_cli('rollback')
        self.open.assert_not_called()

    def test_invalid_options_do_not_contact_host(self):
        for options in (('--prefix', '../bad', '--graph-sha256', 'e'*64, '--metadata-sha256', 'f'*64),
                        ('--prefix', 'datasets/test', '--graph-sha256', 'bad', '--metadata-sha256', 'f'*64)):
            with self.assertRaises(SystemExit):
                self.run_cli('deploy', *options)
        self.remote.assert_not_called()


if __name__ == '__main__':
    unittest.main()
