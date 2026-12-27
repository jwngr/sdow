"""Operator-side release selection for one service per private deployment bucket."""
from contextlib import contextmanager
import hashlib
import ipaddress
import json
import re
import sys

from google.api_core.exceptions import NotFound, PreconditionFailed

from scripts.dataset_storage import open_bucket

CURRENT = 'releases/current.json'
LOCK = 'releases/operation.lock'


@contextmanager
def exclusive(bucket):
    # A VM lock alone can't serialize a release on the old host with a cutover
    # on the new one. Never expire a lock under a slow or disconnected operator.
    lock = bucket.blob(LOCK)
    try:
        lock.upload_from_string(b'busy', if_generation_match=0)
    except PreconditionFailed as error:
        raise RuntimeError('Release or cutover already in progress. Inspect the operation lock.') from error
    try:
        yield
    finally:
        lock.delete(if_generation_match=int(lock.generation))


def artifact(bucket, uri, digest):
    if not re.fullmatch(r'gs://' + re.escape(bucket) + r'/(?:[a-zA-Z0-9_-]+/)*app\.tar\.gz', uri):
        raise ValueError('Expected an application bundle in the target deployment bucket')
    if not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('Invalid release digest')
    return {'uri': uri, 'sha256': digest}


def read(bucket, project, *, allow_missing=False):
    obj = bucket.get_blob(CURRENT)
    if obj is None:
        if allow_missing:
            return None, 0
        raise RuntimeError('Missing release record. Publish the verified serving release first.')
    data = json.loads(obj.download_as_bytes(if_generation_match=obj.generation))
    if data['project'] != project or data['version'] != 1:
        raise ValueError('Unexpected project or release record version')
    ipaddress.IPv4Address(data['ip'])
    if data['previous'] and data.get('unavailable_previous'):
        raise ValueError('Conflicting rollback entries')
    artifact(bucket.name, data['active']['uri'], data['active']['sha256'])
    for item in (data['previous'], data.get('unavailable_previous')):
        if item is not None:
            artifact(bucket.name, item['uri'], item['sha256'])
    return data, obj.generation


class ChecksumMismatch(ValueError):
    pass


def verify_object(bucket, active):
    # A cached local installation can still work after someone deletes or
    # replaces its object. Check the recovery source before publishing it.
    entry = artifact(bucket.name, active['uri'], active['sha256'])
    name = entry['uri'].removeprefix(f'gs://{bucket.name}/')
    if hashlib.sha256(bucket.blob(name).download_as_bytes()).hexdigest() != entry['sha256']:
        raise ChecksumMismatch('Retained release artifact failed verification')
    return entry


def publish(bucket, project, ip, active, before, generation):
    entry = verify_object(bucket, active)
    previous = before and before['active']
    if previous and previous['sha256'] == entry['sha256']:
        previous = before['previous'] or before.get('unavailable_previous')
    record = dict(version=1, project=project, ip=ip, active=entry, previous=previous)
    if previous:
        # Emergency rollback can succeed from disk after the outgoing object
        # is lost. Keep its identity for repair, but never offer it as usable.
        try:
            verify_object(bucket, previous)
        except (NotFound, ChecksumMismatch):
            record.update(previous=None, unavailable_previous=previous)
            print('WARNING: No verified rollback bundle. Restore the previous object and run publish.',
                  file=sys.stderr)
    if record != before:
        obj = bucket.blob(CURRENT)
        obj.cache_control = 'no-store'
        obj.upload_from_string(json.dumps(record), content_type='application/json',
                               if_generation_match=generation)
    return record
