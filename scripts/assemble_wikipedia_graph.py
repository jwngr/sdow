#!/usr/bin/env python3
"""Build an SDOW packed graph and title database from four local SQL dumps."""
import argparse
import concurrent.futures
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sdow.packed_graph import PackedGraph
from sdow.title_hash import TITLE_INDEX, register_title_hash


def create_metadata(work, wiki):
  db = sqlite3.connect(work / 'metadata.sqlite')
  db.executescript('PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA temp_store=MEMORY; PRAGMA cache_size=-262144;')
  register_title_hash(db)
  db.executescript('''
    CREATE TABLE pages (id INTEGER PRIMARY KEY, title TEXT NOT NULL, is_redirect INTEGER NOT NULL, target_id INTEGER);
    CREATE TABLE packed_dataset_info (wiki TEXT NOT NULL);
    CREATE TABLE unicode_title_keys (
      title_key TEXT NOT NULL, page_id INTEGER NOT NULL,
      PRIMARY KEY (title_key, page_id)
    ) WITHOUT ROWID;
  ''')
  meta_path = work / 'pages_meta.bin'
  batch_size = 50000
  page_batch = []
  unicode_batch = []
  record_struct = struct.Struct('<IBII')
  with meta_path.open('rb', buffering=1024 * 1024) as f:
    header = f.read(8)
    if len(header) != 8:
      raise ValueError('Truncated pages_meta.bin header')
    _page_map_len, page_count = struct.unpack('<II', header)
    for _ in range(page_count):
      rec = f.read(record_struct.size)
      if len(rec) != record_struct.size:
        raise ValueError('Truncated pages_meta.bin record')
      page_id, is_redirect, target_id, title_len = record_struct.unpack(rec)
      title_bytes = f.read(title_len)
      if len(title_bytes) != title_len:
        raise ValueError('Truncated pages_meta.bin title')
      title_str = title_bytes.decode('utf-8', errors='replace')
      target = target_id if target_id else None
      page_batch.append((page_id, title_str, is_redirect, target))
      if len(title_bytes) > len(title_str):
        unicode_batch.append((title_str.casefold(), page_id))
      if len(page_batch) >= batch_size:
        db.executemany('INSERT INTO pages VALUES (?, ?, ?, ?)', page_batch)
        page_batch.clear()
      if len(unicode_batch) >= batch_size:
        db.executemany('INSERT INTO unicode_title_keys VALUES (?, ?)', unicode_batch)
        unicode_batch.clear()
  if page_batch:
    db.executemany('INSERT INTO pages VALUES (?, ?, ?, ?)', page_batch)
  if unicode_batch:
    db.executemany('INSERT INTO unicode_title_keys VALUES (?, ?)', unicode_batch)
  db.execute(TITLE_INDEX)
  db.execute('INSERT INTO packed_dataset_info VALUES (?)', (wiki,))
  db.commit()
  db.executescript('PRAGMA journal_mode=DELETE; PRAGMA synchronous=NORMAL;')
  result = db.execute('PRAGMA quick_check').fetchone()[0]
  if result != 'ok':
    raise ValueError('Metadata database failed integrity check: ' + result)
  db.close()


def file_hash(path):
  with path.open('rb') as source:
    return hashlib.file_digest(source, 'sha256').hexdigest()


def validate_samples(work, graph):
  outgoing, incoming = {}, {}
  checked = 0
  with (work / 'edges.bin').open('rb') as edges:
    count = min(4096, graph.edges)
    for sample in range(count):
      edges.seek(8 * (graph.edges * sample // count))
      raw = edges.read(8)
      if len(raw) != 8:
        raise ValueError('Truncated packed edges')
      key = struct.unpack('<Q', raw)[0]
      source, target = key >> 32, key & 0xffffffff
      outgoing.setdefault(source, set()).add(target)
      incoming.setdefault(target, set()).add(source)
      checked += 1
  # Exhaust each sampled list once, including the decoder's final length check.
  for expected, fetch in ((outgoing, graph.fetch_outgoing_links), (incoming, graph.fetch_incoming_links)):
    for node, neighbors in fetch(expected):
      for neighbor in neighbors:
        expected[node].discard(neighbor)
    if any(expected.values()):
      raise ValueError('Packed graph does not contain a sampled edge in both directions')
  if graph.edges and not checked:
    raise ValueError('Could not verify any packed edges')
  return checked


def lock_work(work):
  lock = (work / '.build.lock').open('a+')
  try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
  except BlockingIOError:
    lock.close()
    raise RuntimeError('Build directory is already in use')
  return lock


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('dumps', type=Path, help='directory containing page.sql.gz, redirect.sql.gz, linktarget.sql.gz, and pagelinks.sql.gz')
  parser.add_argument('output', type=Path, help='new output directory')
  args = parser.parse_args()
  source, output = args.dumps.resolve(), args.output.absolute()
  if output.exists():
    parser.error('output already exists')
  if not output.parent.is_dir():
    parser.error('output parent directory does not exist')
  names = ('page', 'redirect', 'linktarget', 'pagelinks')
  for name in names:
    if not (source / (name + '.sql.gz')).is_file():
      parser.error('missing ' + str(source / (name + '.sql.gz')))
  for tool in ('rustc', 'gzip'):
    if not shutil.which(tool):
      raise RuntimeError(f'{tool} is required to build the Wikipedia graph')
  source_info = None
  source_manifest = source / 'dump_manifest.json'
  if source_manifest.exists():
    source_info = json.loads(source_manifest.read_text())
    if source_info.get('format') != 'sdow-dump-v1':
      raise ValueError('Unsupported dump manifest')
    wiki = source_info.get('wiki', 'enwiki')
    if not isinstance(wiki, str) or not re.fullmatch(r'[a-z0-9_]+wiki', wiki):
      raise ValueError('Invalid wiki identifier in dump manifest')
    def verify_sha1(name):
      with (source / (name + '.sql.gz')).open('rb') as f:
        if hashlib.file_digest(f, 'sha1').hexdigest() != source_info.get('sha1', {}).get(name):
          raise ValueError('Input checksum mismatch for ' + name)

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(names)) as executor:
      futures = [executor.submit(verify_sha1, name) for name in names]
      for future in futures:
        future.result()
  else:
    print('Warning: no dump manifest found; inputs are not verified.', file=sys.stderr, flush=True)
  work = Path(tempfile.mkdtemp(prefix='.' + output.name + '.partial-', dir=output.parent))
  work_lock = lock_work(work)
  print('Building in', work, flush=True)
  try:
    binary = work / '.dump-builder'
    tmp = work / '.dump-builder.tmp'
    try:
      subprocess.run(['rustc', '--edition=2021', '-O', str(ROOT / 'sdow/rust/dump_builder.rs'), '-o', str(tmp)], check=True)
      os.replace(tmp, binary)
    finally:
      tmp.unlink(missing_ok=True)
    subprocess.run([str(binary), str(source), str(work)], check=True)
    print('Packing forward and reverse graph', flush=True)
    subprocess.run([sys.executable, str(ROOT / 'sdow/pack_graph.py'), str(work)], check=True)
    graph = PackedGraph(work / 'graph.bin')
    manifest = {
        'format': graph.format,
        'nodes_in_id_range': graph.nodes,
        'edges': graph.edges,
        'source': source_info,
        'sampled_edges_verified': validate_samples(work, graph),
    }
    graph.close()
    print('Checksumming graph', flush=True)
    manifest['graph_sha256'] = file_hash(work / 'graph.bin')
    print('Building title and redirect database', flush=True)
    create_metadata(work, source_info.get('wiki', 'enwiki') if source_info else 'enwiki')
    metadata = sqlite3.connect(work / 'metadata.sqlite')
    register_title_hash(metadata)
    metadata.execute('CREATE TABLE packed_graph_info (nodes INTEGER NOT NULL, edges INTEGER NOT NULL, sha256 TEXT NOT NULL)')
    metadata.execute('INSERT INTO packed_graph_info VALUES (?, ?, ?)', (manifest['nodes_in_id_range'], manifest['edges'], manifest['graph_sha256']))
    # Keep the dump date with the metadata that is deployed alongside the graph.
    metadata.execute('CREATE TABLE packed_source_info (dump_date TEXT)')
    metadata.execute('INSERT INTO packed_source_info VALUES (?)', ((source_info or {}).get('date'),))
    metadata.commit()
    metadata.close()
    searches = sqlite3.connect(work / 'searches.sqlite')
    searches.executescript((ROOT / 'sql/createSearchesTable.sql').read_text())
    searches.close()
    (work / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    for name in ('metadata.sqlite', 'graph.bin', 'searches.sqlite', 'manifest.json'):
      with (work / name).open('rb') as completed:
        os.fsync(completed.fileno())
    if output.exists():
      raise FileExistsError(str(output))
    os.rename(work, output)
    work = output
    # Publish first so interruption during cleanup cannot destroy a finished build.
    for name in ('edges.bin', 'redirects.tsv', 'pages_meta.bin', '.dump-builder', '.pack-graph', '.build.lock'):
      (work / name).unlink(missing_ok=True)
  except BaseException:
    print('Build did not finish cleanly; files remain in', work, file=sys.stderr)
    raise
  finally:
    work_lock.close()
  print('Completed', output, flush=True)


if __name__ == '__main__':
  main()
