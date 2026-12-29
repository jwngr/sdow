"""Backup failure must make the existing uptime endpoint unhealthy."""
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.error import HTTPError

from infra.gcp import health_check


class HealthCheckTest(unittest.TestCase):
    def test_scheduled_failure_reaches_health_marker_and_recovers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'last_backup.json').write_text(json.dumps({'timestamp': time.time()}))
            reply = mock.MagicMock()
            reply.__enter__.return_value.status = 200
            status = {'sdow-scheduled-backup.service': 'exit-code'}
            def systemctl(args, **kwargs):
                if args[:2] == ['systemctl', 'show']:
                    return SimpleNamespace(returncode=0, stdout=status.get(args[2], 'success'))
                return SimpleNamespace(returncode=0, stdout='')
            with mock.patch.object(health_check, 'HISTORY', root), \
                 mock.patch.object(health_check, 'CONTROL', root), \
                 mock.patch.object(health_check.urllib.request, 'urlopen', return_value=reply), \
                 mock.patch.object(health_check.shutil, 'disk_usage', return_value=SimpleNamespace(free=10 * 1024**3)), \
                 mock.patch.object(health_check.subprocess, 'run', side_effect=systemctl):
                with self.assertRaises(SystemExit):
                    health_check.main()
                self.assertIn('scheduled_backup_failed', (root / 'unhealthy').read_text())
                status['sdow-scheduled-backup.service'] = 'success'
                health_check.main()
                self.assertFalse((root / 'unhealthy').exists())

    def test_backup_age_and_backend_failure_classification(self):
        now = 1_800_000_000
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / 'last_backup.json'
            reply = mock.MagicMock()
            reply.__enter__.return_value.status = 200
            with mock.patch.object(health_check, 'HISTORY', root), \
                 mock.patch.object(health_check.time, 'time', return_value=now), \
                 mock.patch.object(health_check.urllib.request, 'urlopen', return_value=reply) as urlopen, \
                 mock.patch.object(health_check.shutil, 'disk_usage', return_value=SimpleNamespace(free=10 * 1024**3)), \
                 mock.patch.object(health_check.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='success')):
                for timestamp, problems in (
                    (now, []),
                    (now - 9 * 86400, []),
                    (now - 9 * 86400 - 1, ['backup_stale']),
                    (now + 1, ['backup_unverified']),
                    ('NaN', ['backup_unverified']),
                    ('Infinity', ['backup_unverified']),
                    (10**350, ['backup_unverified']),
                ):
                    with self.subTest(timestamp=timestamp):
                        marker.write_text(json.dumps({'timestamp': timestamp}))
                        self.assertEqual(health_check.collect_problems(), problems)

                marker.write_text(json.dumps({'timestamp': now}))
                urlopen.side_effect = HTTPError('http://localhost/ok', 503, 'Unavailable', {}, None)
                self.assertEqual(health_check.collect_problems(), ['backend_unhealthy'])
                urlopen.side_effect = OSError('Connection refused')
                self.assertEqual(health_check.collect_problems(), ['backend_unreachable'])

    def test_failure_marker_precedes_bounded_cloud_attempt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def timeout(command, **kwargs):
                self.assertEqual((root / 'unhealthy').read_text(), 'backup_failed\n')
                self.assertEqual(command[-2:], ['--report', 'backup_failed'])
                self.assertEqual(kwargs['timeout'], 15)
                raise subprocess.TimeoutExpired(command, 15)
            with mock.patch.object(health_check, 'CONTROL', root), \
                 mock.patch.object(health_check, 'collect_problems', return_value=['backup_failed']), \
                 mock.patch.object(health_check.subprocess, 'run', side_effect=timeout):
                with self.assertRaises(SystemExit) as result:
                    health_check.main()
            self.assertEqual(result.exception.code, 1)
            self.assertEqual((root / 'unhealthy').read_text(), 'backup_failed\n')

    def test_marker_write_or_replace_failure_still_reports_codes(self):
        for failure in ('write', 'replace'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                if failure == 'write':
                    (root / '.unhealthy.tmp').mkdir()
                replace = (mock.patch.object(health_check.os, 'replace', side_effect=OSError('sensitive detail'))
                           if failure == 'replace' else mock.patch.object(health_check.os, 'replace', wraps=health_check.os.replace))
                with mock.patch.object(health_check, 'CONTROL', root), \
                     mock.patch.object(health_check, 'collect_problems', return_value=['disk_below_2gib']), \
                     mock.patch.object(health_check, 'report_failure') as report, replace:
                    with self.assertRaises(SystemExit) as result:
                        health_check.main()
                self.assertEqual(result.exception.code, 1)
                report.assert_called_once_with(['disk_below_2gib', 'health_marker_write_failed'])
                self.assertFalse((root / 'unhealthy').exists())

    def test_cloud_payload_contains_only_allowlisted_codes(self):
        from google.cloud import logging as cloud_logging
        with mock.patch.object(cloud_logging, 'Client') as client:
            codes = ['backup_failed', 'disk_below_2gib']
            self.assertEqual(health_check.write_cloud_failure(codes), 0)
            client.return_value.logger.assert_called_once_with('sdow-health')
            client.return_value.logger.return_value.log_struct.assert_called_once_with(
                {'event': 'health_failure', 'codes': codes}, severity='ERROR')
        with mock.patch.object(cloud_logging, 'Client') as client:
            self.assertEqual(health_check.write_cloud_failure(['https://example.invalid/private']), 1)
            self.assertEqual(health_check.write_cloud_failure([]), 1)
            client.assert_not_called()

    def test_healthy_result_does_not_report_failure(self):
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(health_check, 'CONTROL', Path(directory)), \
             mock.patch.object(health_check, 'collect_problems', return_value=[]), \
             mock.patch.object(health_check, 'report_failure') as report:
            health_check.main()
            report.assert_not_called()


if __name__ == '__main__':
    unittest.main()
