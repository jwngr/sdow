"""Compile and run the standalone Rust Wikipedia dump preparation stage."""
import os
import shutil
import subprocess
from pathlib import Path


def executable(work):
    """Compile the Rust preparer into this private working directory."""
    work = Path(work)
    binary = work / '.dump-prepare'
    source = Path(__file__).resolve().parent / 'rust' / 'dump_prepare.rs'
    compiler = shutil.which('rustc')
    if not compiler:
        raise RuntimeError('Rust dump preparation requires rustc')
    temporary = work / '.dump-prepare.tmp'
    try:
        subprocess.run([compiler, '--edition=2021', '-O', str(source), '-o', str(temporary)], check=True)
        os.replace(temporary, binary)
    finally:
        temporary.unlink(missing_ok=True)
    return binary


def prepare(dumps, work):
    """Write the Python preparer's stage.sqlite and redirects.tsv outputs."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    if (work / 'stage.sqlite').exists() or (work / 'redirects.tsv').exists():
        raise RuntimeError(f'Preparation outputs already exist in {work}; inspect or remove the partial outputs and choose an empty work directory')
    subprocess.run([str(executable(work)), str(Path(dumps)), str(work)], check=True)


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dumps', type=Path, help='directory containing page.sql.gz, redirect.sql.gz, and linktarget.sql.gz')
    parser.add_argument('work', type=Path, help='existing or new private working directory')
    args = parser.parse_args()
    prepare(args.dumps, args.work)


if __name__ == '__main__':
    main()
