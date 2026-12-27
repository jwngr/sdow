import unittest
from unittest import mock

from infra.gcp import rehearse_release as lab


class RehearsalGuardTest(unittest.TestCase):
    def test_refuses_unrelated_hosts_before_reaching_service(self):
        inputs = [
            ['other-project'],
            ['sdow-staging', 'other-vm'],
            ['sdow-staging', 'sdow-rehearse-example', '456'],
            ['sdow-staging', 'sdow-rehearse-example', '123', ''],
        ]
        for metadata in inputs:
            with self.subTest(metadata=metadata), mock.patch.object(lab.command, 'metadata', side_effect=metadata), \
                    mock.patch.object(lab.command, 'check_backup') as backup:
                with self.assertRaises(RuntimeError):
                    lab.guard('123')
                backup.assert_not_called()

    def test_disposable_bootstrap_matches_existing_template(self):
        template = lab.Path(__file__).with_name('startup.sh').read_text()
        startup = (template.replace('__SDOW_OFFLINE__', '1')
                   .replace('__SDOW_HOSTNAME__', 'lab.invalid')
                   .replace('__ALLOW_EMPTY_HISTORY__', '1'))
        values = ['sdow-staging', 'sdow-rehearse-example', '123', startup]
        with mock.patch.object(lab.command, 'metadata', side_effect=values), \
                mock.patch.object(lab.Path, 'exists', return_value=False), \
                mock.patch.object(lab.command, 'check_backup', side_effect=RuntimeError('backup')):
            with self.assertRaisesRegex(RuntimeError, 'backup'):
                lab.guard('123')
