"""Tests for the active-VM backup guard."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from infra.gcp import scheduled_backup


class ScheduledBackupTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.marker = Path(self.directory.name) / 'active-ip'
        self.marker.write_text('203.0.113.10\n')
        self.path = mock.patch.object(scheduled_backup, 'ACTIVE_IP', self.marker)
        self.path.start()
        self.addCleanup(self.path.stop)

    def invoke(self, actual=b'203.0.113.10', metadata_error=None, backup_error=None):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = actual
        with mock.patch.object(scheduled_backup.urllib.request, 'urlopen',
                               side_effect=metadata_error, return_value=response), \
             mock.patch.object(scheduled_backup.subprocess, 'run', side_effect=backup_error) as run, \
             contextlib.redirect_stdout(io.StringIO()):
            result = scheduled_backup.main()
        return result, run

    def test_active_vm_runs_backup(self):
        result, run = self.invoke()
        self.assertEqual(result, 0)
        run.assert_called_once_with(['systemctl', 'start', 'sdow-backup.service'], check=True, timeout=3600)

    def test_other_vm_skips_backup(self):
        result, run = self.invoke(actual=b'203.0.113.11')
        self.assertEqual(result, 1)
        run.assert_not_called()

    def test_unknown_or_invalid_identity_fails_closed(self):
        for metadata_error, actual in [(OSError('unreachable'), b''), (None, b'bad')]:
            with self.subTest(metadata_error=metadata_error, actual=actual):
                result, run = self.invoke(actual=actual, metadata_error=metadata_error)
                self.assertEqual(result, 1)
                run.assert_not_called()
        self.marker.unlink()
        result, run = self.invoke()
        self.assertEqual(result, 1)
        run.assert_not_called()

    def test_backup_failure_is_reported(self):
        import subprocess
        result, run = self.invoke(backup_error=subprocess.CalledProcessError(1, 'systemctl'))
        self.assertEqual(result, 1)
        run.assert_called_once()


if __name__ == '__main__':
    unittest.main()
