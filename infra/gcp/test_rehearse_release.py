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
