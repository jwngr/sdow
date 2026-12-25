#!/usr/bin/env python3
"""Expose operational failures to the existing HTTPS uptime check."""
import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

CONTROL = Path('/var/lib/sdow-control')
HISTORY = Path('/var/lib/sdow')


def collect_problems():
    problems = []
    for service in ('nginx', 'sdow-trial.service'):
        result = subprocess.run(['systemctl', 'is-active', '--quiet', service], timeout=10)
        if result.returncode:
            problems.append(service + '_inactive')
    try:
        with urllib.request.urlopen('http://127.0.0.1:8000/ok', timeout=10) as response:
            if response.status != 200:
                problems.append('backend_unhealthy')
    except OSError:
        problems.append('backend_unreachable')
    if shutil.disk_usage(HISTORY).free < 2 * 1024**3:
        problems.append('disk_below_2gib')
    try:
        timestamp = float(json.loads((HISTORY / 'last_backup.json').read_text())['timestamp'])
        if time.time() - timestamp > 9 * 86400:
            problems.append('backup_stale')
    except (OSError, ValueError, KeyError, TypeError):
        problems.append('backup_unverified')
    backup = subprocess.run(['systemctl', 'show', 'sdow-backup.service', '--property=Result', '--value'],
                            capture_output=True, text=True, timeout=10)
    if backup.returncode or backup.stdout.strip() != 'success':
        problems.append('backup_failed')
    scheduled = subprocess.run(['systemctl', 'show', 'sdow-scheduled-backup.service', '--property=Result', '--value'],
                               capture_output=True, text=True, timeout=10)
    if scheduled.returncode or scheduled.stdout.strip() != 'success':
        problems.append('scheduled_backup_failed')
    cert = subprocess.run(['openssl', 'x509', '-in', '/etc/sdow/tls/current/fullchain.pem',
                           '-noout', '-checkend', str(7 * 86400)],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    if cert.returncode:
        problems.append('tls_invalid_or_expiring')
    return problems


def main():
    try:
        problems = collect_problems()
    except Exception:
        # A monitoring failure must not be reported as a healthy service.
        problems = ['health_check_error']
    target = CONTROL / 'unhealthy'
    if problems:
        temporary = CONTROL / '.unhealthy.tmp'
        temporary.write_text(','.join(problems) + '\n')
        os.replace(temporary, target)
        print('SDOW_HEALTH_FAIL ' + ','.join(problems), flush=True)
        raise SystemExit(1)
    target.unlink(missing_ok=True)
    print('SDOW_HEALTH_OK', flush=True)


if __name__ == '__main__':
    main()
