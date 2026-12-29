#!/usr/bin/env python3
"""Pack deduplicated TSV edges as two CSR arrays indexed by Wikipedia page ID."""
import argparse
import contextlib
import itertools
import json
import os
import resource
import sqlite3
import struct
import subprocess
import sys
from array import array
from pathlib import Path

if __package__:
  from .packed_graph import MAGIC, DENSE_MAGIC
else:
  from packed_graph import MAGIC, DENSE_MAGIC


def max_rss_bytes(who):
  """Normalize getrusage peak RSS to bytes on Linux and macOS."""
  rss = resource.getrusage(who).ru_maxrss
  return rss * 1024 if sys.platform.startswith('linux') else rss


def write_direction(out, nodes, count, pairs):
  """Stream sorted links, buffering only the sparse index and a chunk of deltas."""
  header = out.tell()
  out.write(bytes(8))
  groups = bytearray(12 * ((nodes + 63) // 64))
  entries = bytearray()
  data = bytearray()
  emitted = size = mask = rank = group = 0
  previous_node = -1
  for node, row in itertools.groupby(pairs, key=lambda pair: pair[0]):
    if not previous_node < node < nodes:
      raise ValueError('Invalid or unsorted page ID')
    previous_node = node
    while group < node // 64:
      struct.pack_into('<IQ', groups, group * 12, rank, mask)
      group += 1
      rank, mask = len(entries) // 8, 0
    mask |= 1 << (node % 64)
    start = size + len(data)
    last = degree = 0
    for _, neighbor in row:
      if not last <= neighbor < nodes or (degree and neighbor == last):
        raise ValueError('Invalid or unsorted neighbor')
      delta = neighbor - last
      while delta >= 128:
        data.append(128 | (delta & 127))
        delta >>= 7
      data.append(delta)
      last = neighbor
      degree += 1
      if len(data) >= 1024 * 1024:
        size += out.write(data)
        data.clear()
    if size + len(data) >= 2**32:
      raise ValueError('Encoded links must fit in 32-bit byte offsets per direction')
    entries.extend(struct.pack('<II', start, degree))
    emitted += degree
  if emitted != count:
    raise ValueError('Edge count changed')
  size += out.write(data)
  if nodes:
    struct.pack_into('<IQ', groups, group * 12, rank, mask)
  rows = len(entries) // 8
  for empty in range(group + 1, len(groups) // 12):
    struct.pack_into('<I', groups, empty * 12, rows)
  out.write(groups)
  out.write(entries)
  out.write(struct.pack('<I', size))
  end = out.tell()
  out.seek(header)
  out.write(struct.pack('<II', size, rows))
  out.seek(end)


def binary_pairs(stream):
  pending = b''
  while chunk := stream.read(1024 * 1024):
    chunk = pending + chunk
    complete = len(chunk) // 8 * 8
    pending = chunk[complete:]
    for (key,) in struct.iter_unpack('<Q', chunk[:complete]):
      yield key >> 32, key & 0xffffffff
  if pending:
    raise ValueError('Packed sorter returned a partial edge key')


def text_pairs(stream, reverse):
  for line in stream:
    a, b = map(int, line.split())
    yield (b, a) if reverse else (a, b)


@contextlib.contextmanager
def sorted_pairs(work, source, binary, reverse):
  if binary:
    if not reverse:
      yield binary_pairs(source)
      return
    if __package__:
      from .edge_sort import sort_process
    else:
      from edge_sort import sort_process
    sorter = sort_process(work, 'reverse', source, subprocess.PIPE)
  else:
    keys = ['-k2,2n', '-k1,1n'] if reverse else ['-k1,1n', '-k2,2n']
    sorter = subprocess.Popen(['sort', '-S', '64M', '-T', str(work), '-t', '\t', *keys],
                              stdin=source, stdout=subprocess.PIPE, env=dict(os.environ, LC_ALL='C'),
                              bufsize=1024 * 1024)
  try:
    with sorter.stdout:
      yield binary_pairs(sorter.stdout) if binary else text_pairs(sorter.stdout, reverse)
    if sorter.wait():
      raise RuntimeError('Edge sort failed')
  finally:
    if sorter.poll() is None:
      with contextlib.suppress(ProcessLookupError):
        sorter.terminate()
      sorter.wait()


def write_dense_header(out, nodes, count, pairs):
  """Number the union of sources and targets in page ID order, including ID zero."""
  mapping = array('I', [0]) * nodes
  for a, b in pairs:
    if not (0 <= a < nodes and 0 <= b < nodes):
      raise ValueError('Invalid edge endpoint')
    mapping[a] = mapping[b] = 1
  active = array('I')
  for page_id, used in enumerate(mapping):
    if used:
      mapping[page_id] = len(active)
      active.append(page_id)
  out.write(struct.pack('<8sIII', DENSE_MAGIC, nodes, count, len(active)))
  if sys.byteorder != 'little':
    active.byteswap()
  active.tofile(out)
  return mapping, len(active)


def pack(work, binary=False):
  with contextlib.closing(sqlite3.connect(work / 'stage.sqlite')) as db:
    nodes = db.execute('SELECT MAX(id) + 1 FROM pages').fetchone()[0]
  edges = work / ('edges.bin' if binary else 'edges.tsv')
  if binary:
    count, remainder = divmod(edges.stat().st_size, 8)
    if remainder:
      raise ValueError('Packed edge input has a partial key')
  else:
    with edges.open('rb') as source:
      count = sum(chunk.count(b'\n') for chunk in iter(lambda: source.read(4 * 1024 * 1024), b''))
  if not nodes or not 0 < nodes < 2**32 or count >= 2**32:
    raise ValueError('Packed format requires a nonempty page set and fewer than 2^32 IDs and edges')
  graph = work / 'graph.bin'
  with graph.open('wb', buffering=1024 * 1024) as out:
    with edges.open('rb') as source:
      pairs = binary_pairs(source) if binary else text_pairs(source, False)
      mapping, active = write_dense_header(out, nodes, count, pairs)
    for reverse in (False, True):
      with edges.open('rb') as source, sorted_pairs(work, source, binary, reverse) as pairs:
        write_direction(out, active, count, ((mapping[a], mapping[b]) for a, b in pairs))
  return {'nodes_in_id_range': nodes, 'edges': count, 'graph_bytes': graph.stat().st_size,
          'main_peak_rss_bytes': max_rss_bytes(resource.RUSAGE_SELF),
          'sort_peak_rss_bytes': max_rss_bytes(resource.RUSAGE_CHILDREN)}


def pack_binary(work):
  return pack(work, binary=True)


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('work', type=Path)
  args = parser.parse_args()
  print(json.dumps(pack_binary(args.work) if (args.work / 'edges.bin').exists() else pack(args.work)))


if __name__ == '__main__': main()
