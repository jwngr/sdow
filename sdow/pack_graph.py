#!/usr/bin/env python3
"""Pack deduplicated TSV edges as two CSR arrays indexed by Wikipedia page ID."""
import argparse
import contextlib
import json
import os
import resource
import sqlite3
import struct
import subprocess
import sys
from pathlib import Path


def max_rss_bytes(who):
  """Normalize getrusage peak RSS to bytes on Linux and macOS."""
  rss = resource.getrusage(who).ru_maxrss
  return rss * 1024 if sys.platform.startswith('linux') else rss


def pack(work):
  db = sqlite3.connect(work / 'stage.sqlite')
  try:
    nodes = db.execute('SELECT MAX(id) + 1 FROM pages').fetchone()[0]
  finally:
    db.close()
  edges_file = work / 'edges.tsv'
  count = 0
  with edges_file.open('rb') as source:
    while chunk := source.read(4 * 1024 * 1024):
      count += chunk.count(b'\n')
  if not nodes or nodes >= 2**32 or count >= 2**32:
    raise ValueError('Packed format requires a nonempty page set and fewer than 2^32 IDs and edges')
  packed = work / 'graph.bin'
  with packed.open('w+b', buffering=1024 * 1024) as out:
    out.write(struct.pack('<II', nodes, count))
    for direction in (0, 1):
      keys = ['-k1,1n', '-k2,2n'] if direction == 0 else ['-k2,2n', '-k1,1n']
      env = dict(os.environ, LC_ALL='C')
      start = out.tell()
      out.flush()
      out.seek(start + 8 * (nodes + 1))
      sorter = subprocess.Popen(['sort', '-S', '64M', '-T', str(work), '-t', '\t', *keys, str(edges_file)], stdout=subprocess.PIPE, env=env, bufsize=1024 * 1024)
      try:
        with packed.open('r+b', buffering=1024 * 1024) as offsets:
          offsets.seek(start)
          current, emitted = 0, 0
          for line in sorter.stdout:
            a, b = map(int, line.split())
            node, neighbor = (a, b) if direction == 0 else (b, a)
            if node < 0 or neighbor < 0 or node >= nodes or neighbor >= nodes:
              raise ValueError('Edge has an unknown page ID')
            while current <= node:
              offsets.write(struct.pack('<Q', emitted))
              current += 1
            out.write(struct.pack('<I', neighbor))
            emitted += 1
          while current <= nodes:
            offsets.write(struct.pack('<Q', emitted))
            current += 1
          if emitted != count:
            raise ValueError('Edge count changed')
        sorter.stdout.close()
        if sorter.wait():
          raise RuntimeError('Numeric edge sort failed')
      except BaseException:
        sorter.stdout.close()
        with contextlib.suppress(ProcessLookupError): sorter.terminate()
        sorter.wait()
        raise
      out.flush()
  return {'nodes_in_id_range': nodes, 'edges': count, 'graph_bytes': packed.stat().st_size,
          'main_peak_rss_bytes': max_rss_bytes(resource.RUSAGE_SELF),
          'sort_peak_rss_bytes': max_rss_bytes(resource.RUSAGE_CHILDREN)}



def pack_binary(work):
  """Pack sorted unique u64 keys, sorting only the reverse direction."""
  try:
    from sdow.edge_sort import sort_process
  except ModuleNotFoundError:
    from edge_sort import sort_process
  db = sqlite3.connect(work / 'stage.sqlite')
  try:
    nodes = db.execute('SELECT MAX(id) + 1 FROM pages').fetchone()[0]
  finally:
    db.close()
  edges = work / 'edges.bin'
  size = edges.stat().st_size
  if size % 8:
    raise ValueError('Packed edge input has a partial key')
  count = size // 8
  if not nodes or nodes >= 2**32 or count >= 2**32:
    raise ValueError('Packed format requires a nonempty page set and fewer than 2^32 IDs and edges')
  graph = work / 'graph.bin'
  with graph.open('w+b', buffering=1024 * 1024) as out:
    out.write(struct.pack('<II', nodes, count))
    for direction in (0, 1):
      start = out.tell()
      out.flush()
      out.seek(start + 8 * (nodes + 1))
      source = edges.open('rb', buffering=1024 * 1024)
      sorter = None
      if direction:
        sorter = sort_process(work, 'reverse', source, subprocess.PIPE)
        input_stream = sorter.stdout
      else:
        input_stream = source
      try:
        with graph.open('r+b', buffering=1024 * 1024) as offsets:
          offsets.seek(start)
          current = emitted = 0
          previous = -1
          pending = b''
          neighbors = bytearray()
          def fill_offsets(end):
            nonlocal current
            block = struct.pack('<Q', emitted)
            while current <= end:
              take = min(end - current + 1, 65536)
              offsets.write(block * take)
              current += take
          while True:
            chunk = input_stream.read(1024 * 1024)
            if not chunk: break
            chunk = pending + chunk
            complete = len(chunk) // 8 * 8
            pending = chunk[complete:]
            for (key,) in struct.iter_unpack('<Q', chunk[:complete]):
              node, neighbor = key >> 32, key & 0xffffffff
              if key <= previous or node >= nodes or neighbor >= nodes:
                raise ValueError('Invalid or unsorted packed edge input')
              if current <= node: fill_offsets(node)
              neighbors += struct.pack('<I', neighbor)
              if len(neighbors) >= 1024 * 1024:
                out.write(neighbors); neighbors.clear()
              emitted += 1
              previous = key
          if pending: raise ValueError('Packed sorter returned a partial edge key')
          if emitted != count: raise ValueError('Edge count changed')
          fill_offsets(nodes)
          out.write(neighbors)
        if sorter:
          sorter.stdout.close()
          if sorter.wait(): raise RuntimeError('Reverse packed-edge sort failed')
      except BaseException:
        if sorter:
          sorter.stdout.close()
          with contextlib.suppress(ProcessLookupError): sorter.terminate()
          sorter.wait()
        raise
      finally:
        source.close()
      out.flush()
  return {'nodes_in_id_range': nodes, 'edges': count, 'graph_bytes': graph.stat().st_size,
          'main_peak_rss_bytes': max_rss_bytes(resource.RUSAGE_SELF),
          'sort_peak_rss_bytes': max_rss_bytes(resource.RUSAGE_CHILDREN)}

def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('work', type=Path)
  args = parser.parse_args()
  print(json.dumps(pack_binary(args.work) if (args.work / 'edges.bin').exists() else pack(args.work)))


if __name__ == '__main__': main()
