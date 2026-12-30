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
        self.remote = self.enterContext(mock.patch.object(cli, 'remote'))
        self.enterContext(mock.patch('builtins.print'))

    def run_cli(self, action, *options):
        with mock.patch('sys.argv', ['dataset', action, '--target', str(self.path), *options]):
            cli.main()

    def test_invalid_options_do_not_contact_host(self):
        for options in (('--prefix', '../bad', '--graph-sha256', 'e'*64, '--metadata-sha256', 'f'*64),
                        ('--prefix', 'datasets/test', '--graph-sha256', 'bad', '--metadata-sha256', 'f'*64)):
            with self.assertRaises(SystemExit):
                self.run_cli('deploy', *options)
        self.remote.assert_not_called()


if __name__ == '__main__':
    unittest.main()
