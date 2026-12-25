#!/usr/bin/env python3
"""Run the scheduled backup only on the VM holding the production IP."""
import ipaddress
import subprocess
import urllib.request
from pathlib import Path

ACTIVE_IP = Path('/etc/sdow/active-backup-ip')
METADATA_URL = ('http://metadata.google.internal/computeMetadata/v1/instance/'
                'network-interfaces/0/access-configs/0/external-ip')


def main():
    try:
        expected = ipaddress.IPv4Address(ACTIVE_IP.read_text().strip())
        request = urllib.request.Request(METADATA_URL, headers={'Metadata-Flavor': 'Google'})
        with urllib.request.urlopen(request, timeout=5) as response:
            actual = ipaddress.IPv4Address(response.read(64).decode('ascii').strip())
        if actual != expected:
            print('Scheduled backup skipped: this VM does not hold the production IP.', flush=True)
            return 1
        subprocess.run(['systemctl', 'start', 'sdow-backup.service'], check=True, timeout=3600)
        return 0
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError) as exc:
        print(f'Scheduled backup failed: {exc}', flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
