import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from scripts import build_wikipedia_graph


class BuildMonitorTest(unittest.TestCase):
    def test_disk_reserve_is_rechecked_while_build_is_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            process = mock.Mock(pid=123)
            process.poll.return_value = None
            process.wait.side_effect = [subprocess.TimeoutExpired('build', 2), 0]
            disk_usage = [SimpleNamespace(free=3 * 1024**3), SimpleNamespace(free=0)]
            args = ['build_wikipedia_graph.py', str(Path(tmp) / 'dumps'), str(Path(tmp) / 'output')]
            with mock.patch('sys.argv', args), \
                 mock.patch.object(build_wikipedia_graph.subprocess, 'Popen', return_value=process), \
                 mock.patch.object(build_wikipedia_graph.shutil, 'disk_usage', side_effect=disk_usage) as usage, \
                 mock.patch.object(build_wikipedia_graph.os, 'killpg') as kill:
                with self.assertRaises(SystemExit) as exit_error:
                    build_wikipedia_graph.main()
            self.assertEqual(exit_error.exception.code, 1)
            self.assertEqual(usage.call_count, 2)
            process.wait.assert_any_call(timeout=2)
            kill.assert_called_once_with(process.pid, build_wikipedia_graph.signal.SIGTERM)


if __name__ == '__main__':
    unittest.main()
