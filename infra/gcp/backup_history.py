#!/usr/bin/env python3
"""Create a consistent SQLite backup and upload it without public object ACLs."""
import base64
import datetime
import gzip
import hashlib
import json
import os
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path

import requests


def backup(source, work_dir, bucket, billing_project='', acl_mode='private', session=requests):
    if acl_mode not in ('private', 'uniform'):
        raise ValueError('unsupported ACL mode')
    source = Path(source)
    work_dir = Path(work_dir)
    if not source.is_file():
        raise FileNotFoundError('search history does not exist')
    work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.sdow-backup-', dir=work_dir) as directory:
        os.chmod(directory, 0o700)
        snapshot = Path(directory) / 'history.sqlite'
        compressed = Path(directory) / 'history.sql.gz'
        src = sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True, timeout=30)
        dst = sqlite3.connect(snapshot)
        try:
            src.backup(dst, pages=512, sleep=0.1)
            result = dst.execute('PRAGMA quick_check').fetchone()[0]
            if result != 'ok':
                raise RuntimeError('snapshot failed SQLite quick_check')
        finally:
            dst.close()
            src.close()
        with sqlite3.connect(snapshot) as db, gzip.open(compressed, 'wt', encoding='utf-8', compresslevel=6) as output:
            for line in db.iterdump():
                output.write(line + '\n')
        size = compressed.stat().st_size
        with compressed.open('rb') as content:
            md5 = base64.b64encode(hashlib.file_digest(content, 'md5').digest()).decode('ascii')
        metadata = session.get('http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token',
                               headers={'Metadata-Flavor': 'Google'}, timeout=15)
        metadata.raise_for_status()
        token = metadata.json()['access_token']
        now = datetime.datetime.now(datetime.timezone.utc)
        day = now.strftime('%Y%m%d')
        name = f'backups/{day}/searches.sql.gz'
        params = {'uploadType': 'media', 'name': name, 'ifGenerationMatch': '0'}
        if acl_mode == 'private':
            params['predefinedAcl'] = 'private'
        if billing_project:
            params['userProject'] = billing_project
        url = f'https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o'
        headers = {'Authorization': 'Bearer ' + token,
                   'Content-Type': 'application/gzip', 'Content-Length': str(size)}
        with compressed.open('rb') as content:
            response = session.post(url, params=params, data=content, headers=headers, timeout=(30, 900))
            if response.status_code == 412:
                # A second backup on the same UTC day must not overwrite the first.
                stamp = now.strftime('%H%M%S')
                name = f'backups/{day}/searches-{stamp}-{uuid.uuid4().hex}.sql.gz'
                params['name'] = name
                content.seek(0)
                response = session.post(url, params=params, data=content, headers=headers, timeout=(30, 900))
        response.raise_for_status()
        result = response.json()
        if int(result.get('size', -1)) != size or result.get('md5Hash') != md5:
            raise RuntimeError('uploaded backup size or checksum did not match')
        return {'object': name, 'bytes': size, 'generation': result.get('generation')}


def main():
    report = backup(os.environ['SDOW_HISTORY_PATH'], os.environ['SDOW_BACKUP_WORKDIR'],
                    os.environ['SDOW_BACKUP_BUCKET'], os.environ.get('SDOW_BILLING_PROJECT', ''),
                    os.environ.get('SDOW_BACKUP_ACL_MODE', 'private'))
    marker = Path(os.environ['SDOW_BACKUP_WORKDIR']) / 'last_backup.json'
    temp = marker.with_suffix('.tmp')
    temp.write_text(json.dumps({'timestamp': time.time(), **report}), encoding='utf-8')
    os.chmod(temp, 0o600)
    os.replace(temp, marker)
    print('SDOW_BACKUP_OK ' + json.dumps(report, sort_keys=True), flush=True)


if __name__ == '__main__':
    main()
