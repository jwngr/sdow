"""Logging helpers that avoid request data and raw exception messages."""
import json
import logging
import os
import re
from pathlib import Path


class RemoveRequestMetadata(logging.Filter):
  """Prevent Cloud Logging from inferring HTTP and trace data from Flask."""
  def filter(self, record):
    record.http_request = {}
    record.trace = None
    record.span_id = None
    record.trace_sampled = False
    return True


def deployment_versions(data_dir):
  """Return the verified artifact identities recorded by the deployment."""
  try:
    info = json.loads((Path(data_dir).parent / '.ready').read_text())
    digests = info['digests']
    if 'SDOW_APP_SHA256' in os.environ:
      digests['app'] = os.environ['SDOW_APP_SHA256']
    return {name + '_sha256': value for name in ('app', 'graph')
            if isinstance(value := digests.get(name), str) and re.fullmatch(r'[0-9a-f]{64}', value)}
  except (OSError, ValueError, TypeError, KeyError, AttributeError):
    return {}


def safe_error(error):
  """Describe an error using its type and local code locations, not its message."""
  error = getattr(error, 'original_exception', None) or error
  error_type = type(error).__name__
  if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,100}', error_type):
    error_type = 'Exception'
  frames = []
  current = error.__traceback__
  root = Path(__file__).resolve().parent
  while current is not None:
    code = current.tb_frame.f_code
    path = Path(code.co_filename).resolve()
    if path.is_relative_to(root) and re.fullmatch(r'[A-Za-z_][A-Za-z_0-9.<>]{0,100}', code.co_name):
      frames.append({'file': path.name, 'function': code.co_name, 'line': current.tb_lineno})
    current = current.tb_next
  return {'error_type': error_type, 'stack': frames}
