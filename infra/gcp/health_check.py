#!/usr/bin/env python3
"""Expose operational failures to the existing HTTPS uptime check."""
import json
import math
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.error import HTTPError

CONTROL = Path('/var/lib/sdow-control')
HISTORY = Path('/var/lib/sdow')

# Only these fixed codes may leave the VM; never forward journal lines or errors.
FAILURE_CODES = frozenset({
    'nginx_inactive', 'sdow-trial.service_inactive', 'backend_unhealthy',
    'backend_unreachable', 'disk_below_2gib', 'backup_stale', 'backup_unverified',
    'backup_failed', 'scheduled_backup_failed', 'tls_invalid_or_expiring',
    'health_check_error', 'health_marker_write_failed',
})


def write_cloud_failure(problems):
    # The report process receives only allowlisted codes, even if invoked directly.
    if not problems or any(code not in FAILURE_CODES for code in problems):
        return 1
    from google.cloud import logging as cloud_logging
    client = cloud_logging.Client()
    client.logger('sdow-health').log_struct(
        {'event': 'health_failure', 'codes': problems}, severity='ERROR')
    return 0


def report_failure(problems):
    try:
        result = subprocess.run([sys.executable, __file__, '--report', *problems],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        if result.returncode:
            print('SDOW_HEALTH_LOG_FAILED', flush=True)
    except (OSError, subprocess.SubprocessError):
        print('SDOW_HEALTH_LOG_FAILED', flush=True)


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
    except HTTPError as response:
        response.close()
        problems.append('backend_unhealthy')
    except OSError:
        problems.append('backend_unreachable')
    if shutil.disk_usage(HISTORY).free < 2 * 1024**3:
        problems.append('disk_below_2gib')
    try:
        timestamp = float(json.loads((HISTORY / 'last_backup.json').read_text())['timestamp'])
        age_seconds = time.time() - timestamp
        if not math.isfinite(age_seconds) or age_seconds < 0:
            problems.append('backup_unverified')
        elif age_seconds > 36 * 3600:
            problems.append('backup_stale')
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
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
        try:
            temporary.write_text(','.join(problems) + '\n')
            os.replace(temporary, target)
        except OSError:
            # Reporting must still be attempted if the local disk or marker fails.
            problems = [*problems, 'health_marker_write_failed']
        print('SDOW_HEALTH_FAIL ' + ','.join(problems), flush=True)
        report_failure(problems)
        raise SystemExit(1)
    target.unlink(missing_ok=True)
    print('SDOW_HEALTH_OK', flush=True)


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--report':
        raise SystemExit(write_cloud_failure(sys.argv[2:]))
    main()
