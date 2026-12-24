"""Compatibility entry point for the pipeline benchmark."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from sdow.dump_builder import *  # noqa: F401,F403
from sdow.dump_builder import main

if __name__ == '__main__': main()
