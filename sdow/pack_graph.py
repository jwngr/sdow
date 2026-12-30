#!/usr/bin/env python3
"""Pack deduplicated binary edges using consecutive internal page IDs."""
import itertools
import resource
import struct
import sys
from array import array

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
