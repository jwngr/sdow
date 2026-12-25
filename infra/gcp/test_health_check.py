"""Backup failure must make the existing uptime endpoint unhealthy."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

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


if __name__ == '__main__':
    unittest.main()
