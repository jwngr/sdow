#!/usr/bin/env python3
"""Pack deduplicated binary edges using consecutive internal page IDs."""
import argparse
import itertools
import json
import os
import resource
import shutil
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


def _compile_rust_packer(work):
  binary_path = work / '.pack-graph'
  if binary_path.exists():
    return binary_path
  if not shutil.which('rustc'):
    raise RuntimeError('rustc is required to compile pack_graph.rs')
  source_path = Path(__file__).resolve().parent / 'rust' / 'pack_graph.rs'
  tmp_path = work / '.pack-graph.tmp'
  subprocess.run(
      ['rustc', '--edition=2021', '-O', str(source_path), '-o', str(tmp_path)],
      check=True,
  )
  os.replace(tmp_path, binary_path)
  return binary_path


def _read_nodes(work):
  meta_path = work / 'pages_meta.bin'
  with meta_path.open('rb') as meta:
    raw = meta.read(4)
  if len(raw) != 4:
    raise ValueError(f'Truncated {meta_path} header')
  return struct.unpack('<I', raw)[0]


def pack(work, nodes=None):
  work = Path(work)
  if nodes is None:
    nodes = _read_nodes(work)
  edges = work / 'edges.bin'
  count, remainder = divmod(edges.stat().st_size, 8)
  if remainder:
    raise ValueError('Packed edge input has a partial key')
  if not nodes or not 0 < nodes < 2**32 or count >= 2**32:
    raise ValueError('Packed format requires a nonempty page set and fewer than 2^32 IDs and edges')
  packer = _compile_rust_packer(work)
  subprocess.run([str(packer), str(work), str(nodes)], check=True, stdout=subprocess.DEVNULL)
  return {
      'nodes_in_id_range': nodes,
      'edges': count,
      'graph_bytes': (work / 'graph.bin').stat().st_size,
      'main_peak_rss_bytes': max_rss_bytes(resource.RUSAGE_SELF),
      'sort_peak_rss_bytes': max_rss_bytes(resource.RUSAGE_CHILDREN),
  }


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('work', type=Path)
  args = parser.parse_args()
  print(json.dumps(pack(args.work)))


if __name__ == '__main__':
  main()
