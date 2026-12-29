"""Compile and invoke the optional Rust edge mapper and packed graph builder.

Lookup arrays are bounded by `SDOW_DUMP_PREPARE_MAX_PAGE_ID` (default 100,000,000)
and `SDOW_GRAPH_MAX_TARGET_ID` (default 150,000,000). Raising either limit can
substantially increase memory use.
"""
import argparse
import os
import shutil
import subprocess
from pathlib import Path


def executable(work):
  work = Path(work)
  binary = work / '.rust-graph-build'
  if not binary.exists():
    compiler = shutil.which('rustc')
    if not compiler:
      raise RuntimeError('The Rust graph builder requires rustc')
    source = Path(__file__).resolve().parent / 'rust' / 'graph_pack.rs'
    temporary = work / '.rust-graph-build.tmp'
    try:
      subprocess.run([compiler, '--edition=2021', '-O', str(source), '-lsqlite3', '-o', str(temporary)], check=True)
      os.replace(temporary, binary)
    finally:
      temporary.unlink(missing_ok=True)
  return binary


def build(stage, pagelinks, work, graph):
  work = Path(work)
  work.mkdir(parents=True, exist_ok=True)
  subprocess.run([str(executable(work)), 'build', str(stage), str(pagelinks), str(work), str(graph)], check=True)


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('stage', type=Path, help='prepared stage.sqlite')
  parser.add_argument('pagelinks', type=Path, help='pagelinks.sql.gz')
  parser.add_argument('work', type=Path, help='new private edge work directory')
  parser.add_argument('graph', type=Path, help='new graph.bin output path')
  args = parser.parse_args()
  build(args.stage, args.pagelinks, args.work, args.graph)


if __name__ == '__main__':
  main()
