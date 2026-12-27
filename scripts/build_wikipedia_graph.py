#!/usr/bin/env python3
"""Run a packed build with a disk-space reserve and record sampled peak disk use."""
import argparse
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path


def directory_usage(path):
  total = allocated = 0
  for directory, _, files in os.walk(path):
    for file in files:
      with contextlib.suppress(FileNotFoundError):
        stat = (Path(directory) / file).stat()
        total += stat.st_size
        allocated += stat.st_blocks * 512
  return total, allocated


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('dumps', type=Path)
  parser.add_argument('output', type=Path)
  parser.add_argument('--min-free-gib', type=float, default=2)
  parser.add_argument('--prepare-only', action='store_true')
  parser.add_argument('--binary-edges', action='store_true')
  parser.add_argument('--resume-prepared', type=Path)
  args = parser.parse_args()
  if args.min_free_gib < 0:
    parser.error('minimum free space cannot be negative')
  output = args.output.absolute()
  if not output.parent.is_dir():
    parser.error('output parent directory does not exist')
  existing = set(output.parent.glob('.' + output.name + '.partial-*'))
  command = [sys.executable, str(Path(__file__).with_name('assemble_wikipedia_graph.py')), str(args.dumps), str(output)]
  if args.prepare_only: command.append('--prepare-only')
  if args.binary_edges: command.append('--binary-edges')
  if args.resume_prepared: command.extend(['--resume-prepared', str(args.resume_prepared)])
  start = time.monotonic()
  p = subprocess.Popen(command, start_new_session=True)
  peak = peak_allocated = 0
  stopped = False
  try:
    while p.poll() is None:
      paths = set(output.parent.glob('.' + output.name + '.partial-*')) - existing
      if args.resume_prepared: paths.add(args.resume_prepared)
      if output.exists(): paths.add(output)
      for path in paths:
        apparent, allocated = directory_usage(path)
        peak = max(peak, apparent)
        peak_allocated = max(peak_allocated, allocated)
      if shutil.disk_usage(output.parent).free < args.min_free_gib * 1024**3:
        print('Stopping build because the disk reserve was reached; partial files are retained.', file=sys.stderr, flush=True)
        with contextlib.suppress(ProcessLookupError): os.killpg(p.pid, signal.SIGTERM)
        stopped = True
        break
      try:
        p.wait(timeout=2)
      except subprocess.TimeoutExpired:
        pass
    code = p.wait()
  except BaseException:
    with contextlib.suppress(ProcessLookupError): os.killpg(p.pid, signal.SIGTERM)
    p.wait()
    raise
  if stopped or code:
    raise SystemExit(code or 1)
  if args.prepare_only:
    created = set(output.parent.glob('.' + output.name + '.partial-*')) - existing
    if len(created) != 1:
      raise RuntimeError('Could not identify prepared build directory')
    report_dir = created.pop()
    names = ('page', 'redirect', 'linktarget')
  else:
    report_dir = output
    names = ('page', 'redirect', 'linktarget', 'pagelinks')
  apparent, allocated = directory_usage(report_dir)
  peak = max(peak, apparent)
  peak_allocated = max(peak_allocated, allocated)
  input_bytes = sum((args.dumps / (name + '.sql.gz')).stat().st_size for name in names)
  report = {'seconds': round(time.monotonic() - start, 2), 'sampled_peak_working_bytes': peak,
            'sampled_peak_allocated_bytes': peak_allocated, 'compressed_input_bytes': input_bytes}
  if args.resume_prepared and (output / 'prestage_stats.json').exists():
    previous = json.loads((output / 'prestage_stats.json').read_text())
    report['resume_seconds'] = report['seconds']
    report['prepare_seconds'] = previous['seconds']
    report['seconds'] = round(report['seconds'] + previous['seconds'], 2)
    report['sampled_peak_working_bytes'] = max(peak, previous['sampled_peak_working_bytes'])
    report['sampled_peak_allocated_bytes'] = max(peak_allocated, previous.get('sampled_peak_allocated_bytes', 0))
    report['preparation_allocation_sampled'] = 'sampled_peak_allocated_bytes' in previous
  (report_dir / ('prestage_stats.json' if args.prepare_only else 'build_stats.json')).write_text(json.dumps(report, indent=2) + '\n')
  print(json.dumps(report), flush=True)


if __name__ == '__main__': main()
