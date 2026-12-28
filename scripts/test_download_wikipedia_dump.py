import hashlib
import fcntl
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import download_wikipedia_dump as downloader


class DownloadTest(unittest.TestCase):
  def test_directory_lock_prevents_concurrent_downloads(self):
    with tempfile.TemporaryDirectory() as tmp, (Path(tmp)/'.download.lock').open('a+') as held:
      fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
      with mock.patch.object(sys, 'argv', ['download', '20261201', tmp]):
        with self.assertRaisesRegex(RuntimeError, 'Another downloader'):
          downloader.main()

  def test_resume_rejects_server_ignoring_range(self):
    data = b'abcdefgh'
    manifest = ''.join(f'{hashlib.sha1(data).hexdigest()}  enwiki-20261201-{name}.sql.gz\n' for name in ('page', 'redirect', 'linktarget', 'pagelinks')).encode()
    class Response(io.BytesIO):
      status = 200
      headers = {}
    with tempfile.TemporaryDirectory() as tmp:
      partial = Path(tmp)/'page.sql.gz.part'
      partial.write_bytes(b'abc')
      def open_url(url, offset=0):
        return Response(manifest if url.endswith('sha1sums.txt') else data)
      with mock.patch.object(downloader, 'open_url', side_effect=open_url), mock.patch.object(sys, 'argv', ['download', '20261201', tmp, '--workers', '1', '--min-free-gib', '0']):
        with self.assertRaisesRegex(ValueError, 'resume position'):
          downloader.main()
      self.assertEqual(partial.read_bytes(), b'abc')
      self.assertFalse((Path(tmp)/'page.sql.gz').exists())

  def test_resume_and_verify_all_tables(self):
    tables = {name: (name * 4).encode() for name in ('page', 'redirect', 'linktarget', 'pagelinks')}
    manifest = ''.join(f'{hashlib.sha1(data).hexdigest()}  enwiki-20261201-{name}.sql.gz\n' for name, data in tables.items()).encode()

    class Response(io.BytesIO):
      def __init__(self, data, status=200, headers=None):
        super().__init__(data)
        self.status, self.headers = status, headers or {}

    def open_url(url, offset=0):
      if url.endswith('sha1sums.txt'): return Response(manifest)
      name = url.rsplit('-', 1)[1].split('.')[0]
      data = tables[name]
      return Response(data[offset:], 206 if offset else 200, {'Content-Range': f'bytes {offset}-{len(data)-1}/{len(data)}'} if offset else {})

    with tempfile.TemporaryDirectory() as tmp:
      path = Path(tmp)
      (path/'page.sql.gz.part').write_bytes(tables['page'][:3])
      (path/'redirect.sql.gz.part').touch()
      with mock.patch.object(downloader, 'open_url', side_effect=open_url), mock.patch.object(sys, 'argv', ['download', '20261201', tmp, '--workers', '1', '--min-free-gib', '0']):
        downloader.main()
      for name, content in tables.items(): self.assertEqual((path/(name+'.sql.gz')).read_bytes(), content)
      self.assertFalse((path/'page.sql.gz.part').exists())
      self.assertFalse((path/'redirect.sql.gz.part').exists())


  def test_interrupted_manifest_write_leaves_no_partial_manifest(self):
    with tempfile.TemporaryDirectory() as tmp:
      path = Path(tmp) / 'dump_manifest.json'
      manifest = {'format': 'sdow-dump-v1', 'wiki': 'enwiki'}

      def interrupted_write(_manifest, out, **_kwargs):
        out.write('{')
        raise OSError('interrupted write')

      with mock.patch.object(downloader.json, 'dump', side_effect=interrupted_write):
        with self.assertRaisesRegex(OSError, 'interrupted write'):
          downloader.write_manifest(path, manifest)
      self.assertEqual(list(Path(tmp).iterdir()), [])
      downloader.write_manifest(path, manifest)
      self.assertEqual(json.loads(path.read_text()), manifest)
      with self.assertRaisesRegex(ValueError, 'does not match'):
        downloader.write_manifest(path, {**manifest, 'wiki': 'simplewiki'})
      self.assertEqual(json.loads(path.read_text()), manifest)

  def test_recovers_truncated_manifest_and_corrupt_partial_at_eof(self):
    tables = ('page', 'redirect', 'linktarget', 'pagelinks')
    data = b'abcdefgh'
    checksum = hashlib.sha1(data).hexdigest()
    manifest = ''.join(f'{checksum}  enwiki-20261201-{name}.sql.gz\n' for name in tables).encode()
    requests = []

    def open_url(url, offset=0):
      if url.endswith('sha1sums.txt'):
        return io.BytesIO(manifest)
      requests.append((url.rsplit('/', 1)[1], offset))
      if offset == len(data):
        raise urllib.error.HTTPError(url, 416, 'Requested Range Not Satisfiable',
                                     {'Content-Range': f'bytes */{len(data)}'}, None)
      return io.BytesIO(data)

    with tempfile.TemporaryDirectory() as tmp:
      path = Path(tmp)
      (path / 'dump_manifest.json').write_text('{')
      partial = path / 'page.sql.gz.part'
      partial.write_bytes(b'x' * len(data))
      with mock.patch.object(downloader, 'open_url', side_effect=open_url), mock.patch.object(sys, 'argv', ['download', '20261201', tmp, '--workers', '1', '--min-free-gib', '0']):
        downloader.main()
      self.assertEqual(requests[:2], [('enwiki-20261201-page.sql.gz', len(data)),
                                      ('enwiki-20261201-page.sql.gz', 0)])
      self.assertEqual(json.loads((path / 'dump_manifest.json').read_text())['sha1'],
                       dict.fromkeys(tables, checksum))
      self.assertFalse(partial.exists())
      for table in tables:
        self.assertEqual((path / f'{table}.sql.gz').read_bytes(), data)

  def test_ambiguous_range_error_preserves_partial(self):
    data = b'abcdefgh'
    checksum = hashlib.sha1(data).hexdigest()
    manifest = ''.join(f'{checksum}  enwiki-20261201-{name}.sql.gz\n' for name in ('page', 'redirect', 'linktarget', 'pagelinks')).encode()

    def open_url(url, offset=0):
      if url.endswith('sha1sums.txt'):
        return io.BytesIO(manifest)
      if url.endswith('-page.sql.gz'):
        self.assertEqual(offset, 3)
        raise urllib.error.HTTPError(url, 416, 'Requested Range Not Satisfiable',
                                     {'Content-Range': f'bytes */{len(data)}'}, None)
      return io.BytesIO(data)

    with tempfile.TemporaryDirectory() as tmp:
      partial = Path(tmp) / 'page.sql.gz.part'
      partial.write_bytes(data[:3])
      with mock.patch.object(downloader, 'open_url', side_effect=open_url), mock.patch.object(sys, 'argv', ['download', '20261201', tmp, '--workers', '1', '--min-free-gib', '0']):
        with self.assertRaisesRegex(urllib.error.HTTPError, '416'):
          downloader.main()
      self.assertEqual(partial.read_bytes(), data[:3])
      self.assertFalse((Path(tmp) / 'page.sql.gz').exists())


if __name__ == '__main__': unittest.main()
