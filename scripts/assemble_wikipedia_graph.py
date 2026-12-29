#!/usr/bin/env python3
"""Build an SDOW packed graph and title database from four local SQL dumps."""
import argparse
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
from sdow.wikipedia_dump import stream, stream_fast_links
from sdow.packed_graph import PackedGraph
from sdow.title_hash import TITLE_INDEX, register_title_hash


def create_metadata(work, wiki):
  db = sqlite3.connect(work / 'metadata.sqlite')
  register_title_hash(db)
  db.create_function('casefold', 1, str.casefold, deterministic=True)
  db.execute('ATTACH DATABASE ? AS source', (str(work / 'stage.sqlite'),))
  db.executescript('''
    CREATE TABLE pages (id INTEGER PRIMARY KEY, title TEXT NOT NULL, is_redirect INTEGER NOT NULL, target_id INTEGER);
    CREATE TABLE packed_dataset_info (wiki TEXT NOT NULL);
    CREATE TABLE unicode_title_keys (
      title_key TEXT NOT NULL, page_id INTEGER NOT NULL,
      PRIMARY KEY (title_key, page_id)
    ) WITHOUT ROWID;
    -- The two dumps may disagree. Preserve both the page flag and any resolved mapping.
    INSERT INTO pages SELECT p.id, CAST(p.title AS TEXT), p.is_redirect, r.dst
      FROM source.pages p LEFT JOIN source.redirects r ON r.src = p.id;
  ''')
  db.execute(TITLE_INDEX)
  # ASCII titles are already covered by the hash index. In the UTF-8 dump, titles with
  # more bytes than characters need the supplemental Unicode index.
  db.execute('''INSERT INTO unicode_title_keys
                SELECT casefold(CAST(title AS TEXT)), id FROM source.pages
                WHERE length(title) > length(CAST(title AS TEXT));''')
  db.execute('INSERT INTO packed_dataset_info VALUES (?)', (wiki,))
  db.commit()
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
  binary = (work / 'edges.bin').exists()
  with (work / ('edges.bin' if binary else 'edges.tsv')).open('rb') as edges:
    size = os.fstat(edges.fileno()).st_size
    count = min(4096, graph.edges)
    for sample in range(count):
      if binary:
        edges.seek(8 * (graph.edges * sample // count))
        raw = edges.read(8)
        if len(raw) != 8: raise ValueError('Truncated packed edges')
        key = struct.unpack('<Q', raw)[0]
        source, target = key >> 32, key & 0xffffffff
      else:
        offset = size * sample // count
        edges.seek(offset)
        if offset: edges.readline()
        line = edges.readline()
        if not line: continue
        source, target = map(int, line.split())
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
    raise RuntimeError('Prepared build is already in use')
  return lock


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('dumps', type=Path, help='directory containing page.sql.gz, redirect.sql.gz, linktarget.sql.gz, and pagelinks.sql.gz')
  parser.add_argument('output', type=Path, help='new output directory')
  parser.add_argument('--binary-edges', action='store_true', help='use experimental bounded-memory binary edge sorting (requires rustc)')
  parser.add_argument('--prepare-only', action='store_true', help='prepare indexes from the first three verified dumps')
  parser.add_argument('--resume-prepared', type=Path, help='resume a previously prepared partial directory')
  args = parser.parse_args()
  if args.prepare_only and args.resume_prepared:
    parser.error('prepare and resume cannot be used together')
  source, output = args.dumps.resolve(), args.output.absolute()
  if output.exists():
    parser.error('output already exists')
  if not output.parent.is_dir():
    parser.error('output parent directory does not exist')
  names = ('page', 'redirect', 'linktarget') if args.prepare_only else ('page', 'redirect', 'linktarget', 'pagelinks')
  for name in names:
    if not (source / (name + '.sql.gz')).is_file():
      parser.error('missing ' + str(source / (name + '.sql.gz')))
  source_info = None
  source_manifest = source / 'dump_manifest.json'
  if source_manifest.exists():
    source_info = json.loads(source_manifest.read_text())
    if source_info.get('format') != 'sdow-dump-v1':
      raise ValueError('Unsupported dump manifest')
    wiki = source_info.get('wiki', 'enwiki')
    if not isinstance(wiki, str) or not re.fullmatch(r'[a-z0-9_]+wiki', wiki):
      raise ValueError('Invalid wiki identifier in dump manifest')
    for name in names:
      with (source / (name + '.sql.gz')).open('rb') as f:
        if hashlib.file_digest(f, 'sha1').hexdigest() != source_info.get('sha1', {}).get(name):
          raise ValueError('Input checksum mismatch for ' + name)
  else:
    if args.prepare_only or args.resume_prepared:
      raise ValueError('Preparing or resuming requires a verified dump manifest')
    print('Warning: no dump manifest found; inputs are not verified.', file=sys.stderr, flush=True)
  if args.resume_prepared:
    work = args.resume_prepared.resolve()
    if work.parent != output.parent.resolve() or not work.name.startswith('.' + output.name + '.partial-'):
      raise ValueError('Prepared directory does not belong to the output path')
    work_lock = lock_work(work)
    checkpoint = json.loads((work / 'checkpoint.json').read_text())
    if checkpoint.get('format') != 'sdow-prepared-v2' or checkpoint.get('output') != str(output) or checkpoint.get('source') != source_info:
      raise ValueError('Prepared checkpoint does not match the output or source')
    for name in ('stage.sqlite', 'redirects.tsv'):
      if file_hash(work / name) != checkpoint.get('sha256', {}).get(name):
        raise ValueError('Prepared checkpoint checksum mismatch for ' + name)
    phase = checkpoint.get('phase', 'prepared')
    if phase not in ('prepared', 'edges', 'binary_edges'):
      raise ValueError('Unsupported checkpoint phase')
    reuse_edges = phase in ('edges', 'binary_edges')
    edge_name = 'edges.bin' if phase == 'binary_edges' else 'edges.tsv'
    if reuse_edges and (phase == 'binary_edges') != args.binary_edges:
      raise ValueError('Checkpoint edge format does not match --binary-edges')
    if reuse_edges and file_hash(work / edge_name) != checkpoint.get('sha256', {}).get(edge_name):
      raise ValueError('Prepared checkpoint checksum mismatch for ' + edge_name)
    # Only files generated by a previous attempt in this checkpoint directory are removed.
    cleanup = ['graph.bin', 'metadata.sqlite', 'metadata.sqlite-journal', 'metadata.sqlite-wal', 'metadata.sqlite-shm', 'searches.sqlite', 'searches.sqlite-journal', 'searches.sqlite-wal', 'searches.sqlite-shm', 'manifest.json', 'source.map', 'original.map', 'target.map', '.edge-sort', '.edge-sort.tmp']
    if not reuse_edges: cleanup.extend(('edges.tsv', 'edges.bin'))
    for name in cleanup:
      (work / name).unlink(missing_ok=True)
    for name in ('.binary-sort-forward', '.binary-sort-reverse'):
      shutil.rmtree(work / name, ignore_errors=True)
    for pattern in ('.bsdsort.*', 'sort??????'):
      for path in work.glob(pattern):
        if path.is_file() or path.is_symlink(): path.unlink()
  else:
    work = Path(tempfile.mkdtemp(prefix='.' + output.name + '.partial-', dir=output.parent))
    work_lock = lock_work(work)
  print('Building in', work, flush=True)
  try:
    if args.resume_prepared:
      if reuse_edges:
        print('Reusing verified sorted edges', flush=True)
      else:
        stage = sqlite3.connect(work / 'stage.sqlite')
        if stage.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
          raise ValueError('Prepared stage failed integrity check')
        stage.executescript('PRAGMA temp_store=FILE; PRAGMA cache_size=-32768;')
        stream_fast_links(stage, source, work, binary_edges=args.binary_edges)
        edge_name = 'edges.bin' if args.binary_edges else 'edges.tsv'
        checkpoint['phase'] = 'binary_edges' if args.binary_edges else 'edges'
        checkpoint['sha256'][edge_name] = file_hash(work / edge_name)
        with (work / edge_name).open('rb') as completed: os.fsync(completed.fileno())
        checkpoint_tmp = work / 'checkpoint.json.tmp'
        checkpoint_tmp.write_text(json.dumps(checkpoint, indent=2) + '\n')
        with checkpoint_tmp.open('rb') as completed: os.fsync(completed.fileno())
        os.replace(checkpoint_tmp, work / 'checkpoint.json')
    else:
      stream(source, work, optimized=True, prepare_only=args.prepare_only, binary_edges=args.binary_edges)
    if args.prepare_only:
      stage = sqlite3.connect(work / 'stage.sqlite')
      result = stage.execute('PRAGMA quick_check').fetchone()[0]
      stage.close()
      if result != 'ok': raise ValueError('Prepared stage failed integrity check')
      checkpoint = {'format': 'sdow-prepared-v2', 'phase': 'prepared', 'output': str(output), 'source': source_info,
                    'sha256': {name: file_hash(work / name) for name in ('stage.sqlite', 'redirects.tsv')}}
      (work / 'checkpoint.json').write_text(json.dumps(checkpoint, indent=2) + '\n')
      for name in ('stage.sqlite', 'redirects.tsv', 'checkpoint.json'):
        with (work / name).open('rb') as completed: os.fsync(completed.fileno())
      print('Prepared', work, flush=True)
      return
    print('Packing forward and reverse graph', flush=True)
    subprocess.run([sys.executable, str(ROOT / 'sdow/pack_graph.py'), str(work)], check=True)
    graph = PackedGraph(work / 'graph.bin')
    manifest = {'format': graph.format, 'nodes_in_id_range': graph.nodes, 'edges': graph.edges,
                'source': source_info, 'sampled_edges_verified': validate_samples(work, graph)}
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
    for name in ('stage.sqlite', 'edges.tsv', 'edges.bin', 'redirects.tsv', 'checkpoint.json', '.edge-sort'):
      (work / name).unlink(missing_ok=True)
  except BaseException:
    print('Build did not finish cleanly; files remain in', work, file=sys.stderr)
    raise
  print('Completed', output, flush=True)


if __name__ == '__main__':
  main()
