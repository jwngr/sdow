#!/usr/bin/env python3
"""Download and validate deployment artifacts with bounded disk and memory use."""
import gzip
import hashlib
import json
import os
import re
import shutil
import time
import urllib.parse
import urllib.request
from pathlib import Path

CHUNK_SIZE = 4 * 1024 * 1024
MIN_FREE_BYTES = 2 * 1024**3


def artifact_object(prefix, name):
    """Return a validated deployment object name, preserving root deployments."""
    if prefix and not re.fullmatch(r'[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*', prefix):
        raise ValueError('Invalid artifact prefix')
    return prefix + '/' + name if prefix else name


def download(url, destination, expected, token, compressed=False, reserve=MIN_FREE_BYTES):
    """Replace destination only after full decompression and SHA-256 validation."""
    destination = Path(destination)
    partial = destination.with_name(destination.name + '.partial')
    try:
        request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + token,
                                                      'Accept-Encoding': 'identity'})
        with urllib.request.urlopen(request, timeout=90) as response, partial.open('wb') as out:
            source = gzip.GzipFile(fileobj=response, mode='rb') if compressed else response
            digest = hashlib.sha256()
            while chunk := source.read(CHUNK_SIZE):
                if shutil.disk_usage(destination.parent).free < reserve + len(chunk):
                    raise OSError('Insufficient free disk space for artifact and reserve')
                out.write(chunk)
                digest.update(chunk)
            out.flush()
            os.fsync(out.fileno())
        if digest.hexdigest() != expected:
            raise ValueError('Artifact checksum mismatch: ' + destination.name)
        os.replace(partial, destination)
        print('ARTIFACT_DOWNLOADED', destination.name, destination.stat().st_size, flush=True)
    finally:
        partial.unlink(missing_ok=True)


def main():
    bucket = os.environ['SDOW_ARTIFACT_BUCKET']
    artifacts = [('app.tar.gz', 'app.tar.gz', os.environ['SDOW_APP_SHA256'], False),
                 ('graph.bin.gz', 'graph.bin', os.environ['SDOW_GRAPH_SHA256'], True),
                 ('metadata.sqlite.gz', 'metadata.sqlite', os.environ['SDOW_METADATA_SHA256'], True)]
    for source, name, digest, compressed in artifacts:
        destination = (Path('/opt/sdow') if name == 'app.tar.gz' else Path('/opt/sdow/data')) / name
        url = 'https://storage.googleapis.com/download/storage/v1/b/' + urllib.parse.quote(bucket, safe='')
        source = artifact_object(os.environ.get('SDOW_ARTIFACT_PREFIX', ''), source)
        url += '/o/' + urllib.parse.quote(source, safe='') + '?alt=media'
        if os.environ['SDOW_ARTIFACT_BILLING_PROJECT']:
            url += '&' + urllib.parse.urlencode({'userProject': os.environ['SDOW_ARTIFACT_BILLING_PROJECT']})
        for attempt in range(6):
            try:
                request = urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token',
                                                 headers={'Metadata-Flavor': 'Google'})
                with urllib.request.urlopen(request, timeout=15) as response:
                    token = json.load(response)['access_token']
                download(url, destination, digest, token, compressed=compressed)
                break
            except Exception:
                if attempt == 5:
                    raise
                time.sleep(5 * (attempt + 1))


if __name__ == '__main__':
    main()
