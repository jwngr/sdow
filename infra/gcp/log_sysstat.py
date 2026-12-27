#!/usr/bin/env python3
"""Send one small host-memory snapshot to Cloud Logging after sysstat runs."""
import json
import sys
import urllib.request
from pathlib import Path

METADATA = 'http://metadata.google.internal/computeMetadata/v1/'
FIELDS = {
    'MemTotal': 'total_kib',
    'MemFree': 'free_kib',
    'MemAvailable': 'available_kib',
    'Buffers': 'buffers_kib',
    'Cached': 'cached_kib',
    'SReclaimable': 'reclaimable_slab_kib',
    'Shmem': 'shared_kib',
}


def snapshot(meminfo=Path('/proc/meminfo'), vmstat=Path('/proc/vmstat')):
    values = {}
    for line in meminfo.read_text().splitlines():
        parts = line.split()
        if parts and parts[0].rstrip(':') in FIELDS:
            values[FIELDS[parts[0].rstrip(':')]] = int(parts[1])
    for line in vmstat.read_text().splitlines():
        parts = line.split()
        if parts and parts[0] == 'pgmajfault':
            values['major_faults_total'] = int(parts[1])
            break
    if set(values) != set(FIELDS.values()) | {'major_faults_total'} or any(v < 0 for v in values.values()):
        raise ValueError('Missing or invalid system counters')
    return {'event': 'sysstat_sample', **values}


def metadata(path):
    request = urllib.request.Request(METADATA + path, headers={'Metadata-Flavor': 'Google'})
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.read().decode('utf-8')


def main():
    project = metadata('project/project-id')
    instance = metadata('instance/id')
    zone = metadata('instance/zone').rsplit('/', 1)[-1]
    token = json.loads(metadata('instance/service-accounts/default/token'))['access_token']
    payload = {
        'logName': f'projects/{project}/logs/sdow-sysstat',
        'resource': {'type': 'gce_instance', 'labels': {
            'project_id': project, 'instance_id': instance, 'zone': zone}},
        'entries': [{'jsonPayload': snapshot()}],
    }
    request = urllib.request.Request(
        'https://logging.googleapis.com/v2/entries:write',
        data=json.dumps(payload).encode('utf-8'),
        headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'},
        method='POST')
    with urllib.request.urlopen(request, timeout=10) as response:
        response.read()


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, IndexError) as error:
        print('Could not send sysstat snapshot: ' + type(error).__name__, file=sys.stderr)
        sys.exit(1)
