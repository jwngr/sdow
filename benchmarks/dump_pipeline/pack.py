"""Compatibility entry point for the packer benchmark."""
import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).resolve().parents[2] / 'sdow/pack_graph.py'), run_name='__main__')
