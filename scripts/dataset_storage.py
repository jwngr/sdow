"""Generation-conditional operations on the public Wikipedia dataset bucket."""
import datetime
import re
import subprocess

from google.cloud import storage
from google.auth.credentials import Credentials

PACKED = ('graph.bin.gz', 'metadata.sqlite.gz', 'manifest.json', 'SHA256SUMS')


def check_date(value):
    if not re.fullmatch('[0-9]{8}', value):
        raise ValueError('Expected YYYYMMDD')
    datetime.datetime.strptime(value, '%Y%m%d')
    return value


class GcloudCredentials(Credentials):
    # Allow the SDK to renew an expired CLI token during a multi-GB upload.
    def refresh(self, request):
        self.token = subprocess.check_output(['gcloud', 'auth', 'print-access-token'], text=True).strip()


def open_bucket(name, project):
    client = storage.Client(project=project, credentials=GcloudCredentials())
    return client.bucket(name, user_project=project)


def inventory(bucket, prefix):
    return {obj.name: obj for obj in bucket.list_blobs(prefix=prefix)}


def identity(obj):
    if not obj.crc32c or not obj.generation:
        raise ValueError('Missing checksum or generation: ' + obj.name)
    return dict(size=obj.size, crc32c=obj.crc32c, generation=obj.generation)


def verify_copy(source, target, storage_class):
    if (target is None or target.storage_class != storage_class or
            target.size != source['size'] or target.crc32c != source['crc32c'] or
            (target.name.startswith('latest/') and target.cache_control != 'no-store')):
        raise ValueError('Missing or conflicting destination')


def copy_once(bucket, source, target, storage_class):
    """Resume without overwriting an archive or copying bytes through the operator."""
    existing = bucket.get_blob(target)
    if existing is None:
        dest = bucket.blob(target)
        dest.storage_class = storage_class
        if target.startswith('latest/'):
            dest.cache_control = 'no-store'
        token = None
        while True:
            token, _, _ = dest.rewrite(source, token=token, if_generation_match=0,
                                       if_source_generation_match=source.generation)
            if token is None:
                break
        existing = bucket.get_blob(target)
    verify_copy(identity(source), existing, storage_class)
