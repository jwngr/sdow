import hashlib
import fcntl
import io
import json
import re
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
        with self.assertRaisesRegex(ValueError, rf'resume position for {re.escape(str(partial))}.*Move it aside'):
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

  def test_short_download_remains_resumable_after_checksum_mismatch(self):
    data = b'abcdefghi'
    checksum = hashlib.sha1(data).hexdigest()
    tables = ('page', 'redirect', 'linktarget', 'pagelinks')
    manifest = ''.join(f'{checksum}  enwiki-20261201-{table}.sql.gz\n' for table in tables).encode()
    offsets = []

    def open_url(url, offset=0):
      if url.endswith('sha1sums.txt'):
        return io.BytesIO(manifest)
      offsets.append(offset)
      body = data[offset:6] if offset == 3 else data[offset:]
      response = io.BytesIO(body)
      response.status = 206
      response.headers = {'Content-Range': f'bytes {offset}-8/9', 'Content-Length': str(9 - offset)}
      return response

    with tempfile.TemporaryDirectory() as tmp:
      path = Path(tmp)
      partial = path / 'page.sql.gz.part'
      partial.write_bytes(data[:3])
      for table in tables[1:]:
        (path / f'{table}.sql.gz').write_bytes(data)
      with mock.patch.object(downloader, 'open_url', side_effect=open_url), mock.patch.object(sys, 'argv', ['download', '20261201', tmp, '--min-free-gib', '0']):
        with self.assertRaisesRegex(ValueError, rf'Checksum mismatch for {re.escape(str(partial))}.*Keep it and rerun'):
          downloader.main()
        self.assertEqual(partial.read_bytes(), data[:6])
        self.assertFalse((path / 'page.sql.gz').exists())
        downloader.main()
      self.assertEqual(offsets, [3, 6])
      self.assertEqual((path / 'page.sql.gz').read_bytes(), data)

  def test_interrupted_manifest_write_leaves_no_partial_manifest(self):
    with tempfile.TemporaryDirectory() as tmp:
      path = Path(tmp) / 'dump_manifest.json'
      manifest = {'format': 'sdow-dump-v1', 'wiki': 'enwiki', 'date': '20261201', 'sha1': {}}

      def interrupted_write(_manifest, out, **_kwargs):
        out.write('{')
        raise OSError('interrupted write')

      with mock.patch.object(downloader.json, 'dump', side_effect=interrupted_write):
        with self.assertRaisesRegex(OSError, 'interrupted write'):
          downloader.prepare_downloads(path, manifest)
      self.assertEqual(list(Path(tmp).iterdir()), [])
      downloader.prepare_downloads(path, manifest)
      self.assertEqual(json.loads(path.read_text()), manifest)
      with self.assertRaisesRegex(ValueError, 'does not match'):
        downloader.prepare_downloads(path, {**manifest, 'wiki': 'simplewiki'})
      self.assertEqual(json.loads(path.read_text()), manifest)

  def test_wrong_date_does_not_assign_provenance_to_existing_files(self):
    tables = ('page', 'redirect', 'linktarget', 'pagelinks')
    data = {'20261201': b'original dump', '20261220': b'later dump'}

    def open_url(url, offset=0):
      date = '20261201' if '20261201' in url else '20261220'
      content = data[date]
      if url.endswith('sha1sums.txt'):
        checksum = hashlib.sha1(content).hexdigest()
        content = ''.join(f'{checksum}  enwiki-{date}-{table}.sql.gz\n' for table in tables).encode()
      return io.BytesIO(content)

    with tempfile.TemporaryDirectory() as tmp:
      path = Path(tmp)
      manifest = path / 'dump_manifest.json'
      (path / 'page.sql.gz').write_bytes(data['20261201'])
      with mock.patch.object(downloader, 'open_url', side_effect=open_url) as requests:
        with mock.patch.object(sys, 'argv', ['download', '20261220', tmp, '--min-free-gib', '0']):
          with self.assertRaisesRegex(ValueError, 'does not match the official checksum'):
            downloader.main()
        self.assertEqual(requests.call_count, 1)
        self.assertFalse(manifest.exists())
        with mock.patch.object(sys, 'argv', ['download', '20261201', tmp, '--min-free-gib', '0']):
          downloader.main()
      self.assertEqual(json.loads(manifest.read_text())['date'], '20261201')
      for table in tables:
        self.assertEqual((path / f'{table}.sql.gz').read_bytes(), data['20261201'])

  def test_move_aside_named_files_and_rerun(self):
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
      local_manifest = path / 'dump_manifest.json'
      partial = path / 'page.sql.gz.part'
      corrupt = b'x' * len(data)
      partial.write_bytes(corrupt)
      (path / 'redirect.sql.gz').write_bytes(data)
      with mock.patch.object(downloader, 'open_url', side_effect=open_url), mock.patch.object(sys, 'argv', ['download', '20261201', tmp, '--workers', '1', '--min-free-gib', '0']):
        valid = {'format': 'sdow-dump-v1', 'wiki': 'enwiki', 'date': '20261201',
                 'sha1': dict.fromkeys(tables, checksum)}
        for malformed in ('{', '{}', json.dumps({**valid, 'date': ''}),
                          json.dumps({**valid, 'sha1': {**valid['sha1'], 'page': None}})):
          with self.subTest(malformed=malformed):
            local_manifest.write_text(malformed)
            with self.assertRaisesRegex(ValueError, rf'Malformed manifest {re.escape(str(local_manifest))}.*Move it aside'):
              downloader.main()
            self.assertEqual(local_manifest.read_text(), malformed)
            self.assertEqual(requests, [])
        local_manifest.rename(path / 'dump_manifest.json.backup')

        with self.assertRaisesRegex(ValueError, rf'resume position for {re.escape(str(partial))}.*Move it aside'):
          downloader.main()
        self.assertEqual([offset for name, offset in requests if name.endswith('-page.sql.gz')], [len(data)])
        self.assertEqual(partial.read_bytes(), corrupt)
        self.assertFalse((path / 'page.sql.gz').exists())
        partial.rename(path / 'page.sql.gz.part.backup')
        downloader.main()

      self.assertEqual([offset for name, offset in requests if name.endswith('-page.sql.gz')], [len(data), 0])
      self.assertNotIn(('enwiki-20261201-redirect.sql.gz', 0), requests)
      self.assertEqual(json.loads(local_manifest.read_text())['sha1'], dict.fromkeys(tables, checksum))
      self.assertFalse(partial.exists())
      for table in tables:
        self.assertEqual((path / f'{table}.sql.gz').read_bytes(), data)


if __name__ == '__main__': unittest.main()
