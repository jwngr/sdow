#!/usr/bin/env python3
"""Download and verify one dated set of Wikimedia SQL dumps."""
import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path


DUMP_DATE = re.compile(r'\d{8}')
WIKI_NAME = re.compile(r'[a-z0-9_]+wiki')
SHA1_CHECKSUM = re.compile(r'[0-9a-f]{40}')


def open_url(url, offset=0):
  headers = {'User-Agent': 'SixDegreesOfWikipedia/1.0 (https://github.com/jwngr/sdow)'}
  if offset:
    headers['Range'] = f'bytes={offset}-'
  request = urllib.request.Request(url, headers=headers)
  for attempt in range(5):
    try:
      return urllib.request.urlopen(request, timeout=60)
    except urllib.error.HTTPError as error:
      if error.code != 429 and error.code < 500:
        raise
      if attempt == 4:
        raise
      time.sleep(2**attempt)
    except urllib.error.URLError:
      if attempt == 4:
        raise
      time.sleep(2**attempt)


def digest(path):
  with path.open('rb') as source:
    return hashlib.file_digest(source, 'sha1').hexdigest()


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('date', help='dump date in YYYYMMDD format')
  parser.add_argument('output', type=Path)
  parser.add_argument('--wiki', default='enwiki')
  parser.add_argument('--min-free-gib', type=float, default=2, help='stop if free disk falls below this value')
  parser.add_argument('--workers', type=int, default=2, choices=(1, 2, 3), help='number of simultaneous downloads')
  parser.add_argument('--mirror', default='https://dumps.wikimedia.org', help='HTTPS dump mirror; checksums come from Wikimedia')
  args = parser.parse_args()
  if not DUMP_DATE.fullmatch(args.date) or not WIKI_NAME.fullmatch(args.wiki):
    parser.error('invalid wiki name or date')
  if args.min_free_gib < 0:
    parser.error('minimum free space cannot be negative')
  mirror = urllib.parse.urlsplit(args.mirror)
  if mirror.scheme != 'https' or not mirror.netloc or mirror.username or mirror.password or mirror.query or mirror.fragment:
    parser.error('mirror must be an HTTPS base URL without credentials, query, or fragment')
  args.output.mkdir(parents=True, exist_ok=True)
  with (args.output / '.download.lock').open('a+') as lock:
    try:
      fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
      raise RuntimeError('Another downloader is using this directory')
    download_all(args)


def prepare_downloads(path, provenance):
  malformed = f'Malformed manifest {path}. Move it aside and rerun the same command.'
  try:
    existing = json.loads(path.read_text())
  except FileNotFoundError:
    needs_manifest = True
  except (json.JSONDecodeError, UnicodeDecodeError) as error:
    raise ValueError(malformed) from error
  else:
    if not isinstance(existing, dict) or not isinstance(existing.get('format'), str) or not existing['format']:
      raise ValueError(malformed)
    checksums = existing.get('sha1')
    if not isinstance(checksums, dict):
      raise ValueError(malformed)
    fields = [(existing.get('date'), DUMP_DATE), (existing.get('wiki'), WIKI_NAME)]
    fields.extend((checksums.get(table), SHA1_CHECKSUM) for table in provenance['sha1'])
    if not all(isinstance(value, str) and pattern.fullmatch(value) for value, pattern in fields):
      raise ValueError(malformed)
    if existing != provenance:
      raise ValueError(f'Manifest {path} does not match these inputs. Use the original date and wiki or a new directory.')
    needs_manifest = False

  pending = []
  for table, expected in provenance['sha1'].items():
    completed = path.parent / f'{table}.sql.gz'
    if not completed.exists():
      pending.append(table)
      continue
    if digest(completed) != expected:
      raise ValueError(f'Existing file {completed} does not match the official checksum. Check the date and wiki.')
    print('Verified existing', completed, flush=True)

  if needs_manifest:
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=f'.{path.name}.') as directory:
      temporary = Path(directory) / path.name
      with temporary.open('x') as out:
        json.dump(provenance, out, indent=2)
        out.write('\n')
        out.flush()
        os.fsync(out.fileno())
      os.replace(temporary, path)
  return pending


def download_all(args):
  base = f'https://dumps.wikimedia.org/{args.wiki}/{args.date}'
  data_base = f'{args.mirror.rstrip("/")}/{args.wiki}/{args.date}'
  manifest_url = f'{base}/{args.wiki}-{args.date}-sha1sums.txt'
  with open_url(manifest_url) as response:
    entries = dict((line.split()[-1], line.split()[0]) for line in response.read().decode('ascii').splitlines() if line.split())
  names = ('page', 'redirect', 'linktarget', 'pagelinks')
  checksums = {}
  for name in names:
    remote = f'{args.wiki}-{args.date}-{name}.sql.gz'
    expected = entries.get(remote)
    if expected is None or not SHA1_CHECKSUM.fullmatch(expected):
      raise ValueError('Missing or invalid checksum for ' + remote)
    checksums[name] = expected
  provenance = {'format': 'sdow-dump-v1', 'wiki': args.wiki, 'date': args.date, 'sha1': checksums}
  pending = prepare_downloads(args.output / 'dump_manifest.json', provenance)
  cancelled = threading.Event()
  def download(table):
    remote = f'{args.wiki}-{args.date}-{table}.sql.gz'
    expected = checksums[table]
    dest = args.output / (table + '.sql.gz')
    partial = args.output / (table + '.sql.gz.part')
    print('Downloading', remote, flush=True)
    checksum = hashlib.sha1()
    partial_exists = partial.exists()
    offset = partial.stat().st_size if partial_exists else 0
    if offset:
      with partial.open('rb') as existing:
        while chunk := existing.read(1024 * 1024): checksum.update(chunk)
    if checksum.hexdigest() != expected:
      try:
        response = open_url(f'{data_base}/{remote}', offset)
      except urllib.error.HTTPError as error:
        if not offset or error.code != 416:
          raise
        error.close()
        raise ValueError(f'Mirror rejected the resume position for {partial}. Move it aside and rerun the same command.') from error
      with response:
        if offset and (response.status != 206 or not response.headers.get('Content-Range', '').startswith(f'bytes {offset}-')):
          raise ValueError(f'Mirror did not honor the resume position for {partial}. Move it aside and rerun the same command.')
        with partial.open('ab' if partial_exists else 'xb') as out:
          chunks = 0
          while True:
            if cancelled.is_set():
              raise RuntimeError('Another download failed; partial file retained')
            if chunks % 64 == 0 and shutil.disk_usage(args.output).free < args.min_free_gib * 1024**3:
              raise OSError('Low disk space; partial file retained for resumption')
            chunk = response.read(1024 * 1024)
            if not chunk:
              break
            checksum.update(chunk)
            out.write(chunk)
            chunks += 1
            if chunks % 256 == 0:
              print(f'{table}: {(offset + chunks * 1024 * 1024) // (1024 * 1024)} MiB transferred', flush=True)
    if checksum.hexdigest() != expected:
      raise ValueError(f'Checksum mismatch for {partial}. Keep it and rerun the same command to attempt resumption.')
    os.link(partial, dest)
    partial.unlink()
    print('Verified', dest, flush=True)
  with ThreadPoolExecutor(max_workers=args.workers) as pool:
    futures = [pool.submit(download, table) for table in pending]
    try:
      for future in as_completed(futures):
        future.result()
    except BaseException:
      cancelled.set()
      for future in futures:
        future.cancel()
      raise


if __name__ == '__main__':
  main()
