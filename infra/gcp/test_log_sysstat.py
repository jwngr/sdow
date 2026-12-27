import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from infra.gcp import log_sysstat


class SysstatLoggingTest(unittest.TestCase):
    def test_reads_memory_and_major_faults_and_rejects_missing_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            meminfo = root / 'meminfo'
            vmstat = root / 'vmstat'
            meminfo.write_text('\n'.join(f'{name}: {index} kB' for index, name in enumerate(log_sysstat.FIELDS, 1)))
            vmstat.write_text('pgfault 999\npgmajfault 23\n')
            sample = log_sysstat.snapshot(meminfo, vmstat)
            self.assertEqual(sample['event'], 'sysstat_sample')
            self.assertEqual(sample['cached_kib'], 5)
            self.assertEqual(sample['major_faults_total'], 23)
            vmstat.write_text('pgfault 999\n')
            with self.assertRaises(ValueError):
                log_sysstat.snapshot(meminfo, vmstat)

    def test_writes_structured_entry_for_the_correct_vm(self):
        metadata = {
            'project/project-id': 'example-project',
            'instance/id': '123',
            'instance/zone': 'projects/1/zones/us-central1-c',
            'instance/service-accounts/default/token': '{"access_token":"test-token"}',
        }
        with mock.patch.object(log_sysstat, 'metadata', side_effect=metadata.__getitem__), \
             mock.patch.object(log_sysstat, 'snapshot', return_value={'event': 'sysstat_sample', 'cached_kib': 42}), \
             mock.patch.object(log_sysstat.urllib.request, 'urlopen', return_value=io.BytesIO(b'{}')) as send:
            log_sysstat.main()
        request = send.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(payload['logName'], 'projects/example-project/logs/sdow-sysstat')
        self.assertEqual(payload['resource']['labels'], {
            'project_id': 'example-project', 'instance_id': '123', 'zone': 'us-central1-c'})
        self.assertEqual(payload['entries'][0]['jsonPayload']['cached_kib'], 42)
        self.assertNotIn('test-token', json.dumps(payload))


if __name__ == '__main__':
    unittest.main()
