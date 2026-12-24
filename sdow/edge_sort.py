"""Compile and run the bounded-memory packed-edge external sorter."""
import os
import shutil
import subprocess
from pathlib import Path


def executable(work):
    binary = work / '.edge-sort'
    if not binary.exists():
        source = Path(__file__).resolve().parent / 'native' / 'edge_sort.rs'
        compiler = shutil.which('rustc')
        if not compiler:
            raise RuntimeError('The optional binary-edge builder requires rustc')
        temporary = work / '.edge-sort.tmp'
        try:
            subprocess.run([compiler, '-O', str(source), '-o', str(temporary)], check=True)
            os.replace(temporary, binary)
        finally:
            temporary.unlink(missing_ok=True)
    return binary


def sort_process(work, direction, stdin, stdout):
    directory = work / ('.binary-sort-' + direction)
    # The directory is private to this locked build. A failed attempt may leave runs.
    if directory.exists():
        shutil.rmtree(directory)
    return subprocess.Popen([str(executable(work)), str(directory), direction], stdin=stdin, stdout=stdout, bufsize=1024 * 1024)
