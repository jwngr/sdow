"""Worker private-memory estimates without counting clean mapped graph pages."""
import ctypes
import os
import sys


if sys.platform == 'darwin':
  class _RusageV0(ctypes.Structure):
    _fields_ = [('uuid', ctypes.c_ubyte * 16)] + [(name, ctypes.c_uint64) for name in
      ('user', 'system', 'pkg', 'interrupt', 'pageins', 'wired', 'resident', 'footprint', 'start', 'exit')]
  _libproc = ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True)
  _rusage = _libproc.proc_pid_rusage
  _rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
  _rusage.restype = ctypes.c_int


def worker_memory_bytes(pid):
  if sys.platform == 'darwin':
    info = _RusageV0()
    if _rusage(pid, 0, ctypes.byref(info)):
      code = ctypes.get_errno()
      raise OSError(code, os.strerror(code))
    return info.footprint
  if sys.platform.startswith('linux'):
    with open(f'/proc/{pid}/status', encoding='ascii') as status:
      values = {}
      for line in status:
        if line.startswith(('RssAnon:', 'VmSwap:')):
          key, value = line.split(':', 1)
          values[key] = int(value.split()[0]) * 1024
      if not {'RssAnon', 'VmSwap'}.issubset(values):
        raise OSError('Worker memory metrics unavailable')
      return values['RssAnon'] + values['VmSwap']
  raise OSError('Worker memory monitoring is unsupported on this platform')
