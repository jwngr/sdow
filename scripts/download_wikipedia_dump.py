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
from contextlib import ExitStack
from pathlib import Path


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


def verify_existing(path, expected):
  if digest(path) != expected:
    raise ValueError('Existing file does not match the manifest: ' + str(path))


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('date', help='dump date in YYYYMMDD format')
  parser.add_argument('output', type=Path)
  parser.add_argument('--wiki', default='enwiki')
  parser.add_argument('--min-free-gib', type=float, default=2, help='stop if free disk falls below this value')
  parser.add_argument('--workers', type=int, default=2, choices=(1, 2, 3), help='number of simultaneous downloads')
  parser.add_argument('--mirror', default='https://dumps.wikimedia.org', help='HTTPS dump mirror; checksums come from Wikimedia')
  args = parser.parse_args()
  if not re.fullmatch(r'\d{8}', args.date) or not re.fullmatch(r'[a-z0-9_]+wiki', args.wiki):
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


def write_manifest(path, provenance):
  verified = set()
  try:
    existing = json.loads(path.read_text())
  except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
    # Verify completed files before assigning provenance to this directory.
    for table, expected in provenance['sha1'].items():
      completed = path.parent / f'{table}.sql.gz'
      if completed.exists():
        verify_existing(completed, expected)
        verified.add(completed)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=f'.{path.name}.') as directory:
      temporary = Path(directory) / path.name
      with temporary.open('x') as out:
        json.dump(provenance, out, indent=2)
        out.write('\n')
        out.flush()
        os.fsync(out.fileno())
      os.replace(temporary, path)
  else:
    if existing != provenance:
      raise ValueError('Existing dump manifest does not match these inputs')
  return verified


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
    if expected is None or not re.fullmatch(r'[0-9a-f]{40}', expected):
      raise ValueError('Missing or invalid checksum for ' + remote)
    checksums[name] = expected
  provenance = {'format': 'sdow-dump-v1', 'wiki': args.wiki, 'date': args.date, 'sha1': checksums}
  verified = write_manifest(args.output / 'dump_manifest.json', provenance)
  cancelled = threading.Event()
  def download(table):
    remote = f'{args.wiki}-{args.date}-{table}.sql.gz'
    expected = checksums[table]
    dest = args.output / (table + '.sql.gz')
    if dest.exists():
      if dest not in verified:
        verify_existing(dest, expected)
      print('Verified existing', dest, flush=True)
      return
    partial = args.output / (table + '.sql.gz.part')
    restart = partial.with_name(f'.{partial.name}.restart')
    restart.unlink(missing_ok=True)
    print('Downloading', remote, flush=True)
    checksum = hashlib.sha1()
    partial_exists = partial.exists()
    offset = partial.stat().st_size if partial_exists else 0
    if offset:
      with partial.open('rb') as existing:
        while chunk := existing.read(1024 * 1024): checksum.update(chunk)
    if checksum.hexdigest() != expected:
      url = f'{data_base}/{remote}'
      with ExitStack() as cleanup:
        target = partial
        mode = 'ab' if partial_exists else 'xb'
        try:
          response = open_url(url, offset)
        except urllib.error.HTTPError as error:
          if error.code != 416 or not offset:
            raise
          size = re.fullmatch(r'bytes \*/(\d+)', (error.headers or {}).get('Content-Range', ''))
          if not size or offset < int(size[1]):
            raise
          error.close()
          # A stale mirror could report a shorter file. Verify the replacement
          # before discarding any resumable bytes from the original.
          target = restart
          cleanup.callback(restart.unlink, missing_ok=True)
          response = open_url(url)
          offset = 0
          mode = 'xb'
          checksum = hashlib.sha1()
        with response:
          if offset and (response.status != 206 or not response.headers.get('Content-Range', '').startswith(f'bytes {offset}-')):
            raise ValueError('Server did not honor the requested resume position; partial file retained')
          with target.open(mode) as out:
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
          raise ValueError('Checksum mismatch for ' + remote + '; partial file retained')
        if target != partial:
          os.replace(target, partial)
    os.link(partial, dest)
    partial.unlink()
    print('Verified', dest, flush=True)
  with ThreadPoolExecutor(max_workers=args.workers) as pool:
    futures = [pool.submit(download, table) for table in names]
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
