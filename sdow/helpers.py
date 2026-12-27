"""
Helper classes and methods.
"""

import logging
import os
from math import ceil
from threading import Lock
from time import monotonic, sleep
from urllib.parse import quote

import requests
from urllib3.exceptions import InvalidHeader
from urllib3.util import Retry, Timeout

from sdow.logging_utils import safe_error


WIKIPEDIA_BATCH_SIZE = 50
# Gunicorn runs one process. Keep at most one thread busy with Wikipedia and
# space requests below Wikimedia's limit for identified unauthenticated clients.
_wikipedia_slot = Lock()
_wikipedia_next_start = 0
_wikipedia_paused_until = 0
WIKIPEDIA_COOLDOWN_SECONDS = 5


def local_pages_info(page_ids, database):
  pages = {}
  base = getattr(database, 'wikipedia_base', None)
  if not isinstance(base, str):
    base = 'https://en.wikipedia.org'
  ids = [int(value) for value in page_ids]
  titles = database.fetch_page_titles(ids)
  for page_id in ids:
    title = titles[page_id]
    pages[page_id] = {
        'title': title,
        'url': base + '/wiki/' + quote(title.replace(' ', '_'), safe='/():'),
    }
  return pages


def fetch_wikipedia_details(page_ids, database, timing):
  """Return optional card fields for one batch."""
  global _wikipedia_next_start, _wikipedia_paused_until

  if os.environ.get('SDOW_OFFLINE') == '1':
    return {}
  if not _wikipedia_slot.acquire(blocking=False):
    raise InvalidRequest('Page details are busy.', status_code=503)
  try:
    now = monotonic()
    if now < _wikipedia_paused_until:
      raise InvalidRequest('Page details are temporarily unavailable.', status_code=503,
                           payload={'retryAfterMs': ceil((_wikipedia_paused_until - now) * 1000)})
    sleep(max(0, _wikipedia_next_start - now))
    started = monotonic()
    _wikipedia_next_start = started + 0.35
    timing['wikipedia_batches'] = 1
    try:
      return _fetch_wikipedia_details(page_ids, database.wikipedia_base)
    except (requests.RequestException, ValueError) as error:
      _wikipedia_paused_until = monotonic() + WIKIPEDIA_COOLDOWN_SECONDS
      if isinstance(error, requests.HTTPError) and error.response is not None:
        try:
          retry_after = Retry().get_retry_after(error.response)
        except InvalidHeader:
          retry_after = None
        if retry_after:
          _wikipedia_paused_until = max(_wikipedia_paused_until, monotonic() + retry_after)
      logging.warning({'event': 'wikipedia_details_unavailable', **safe_error(error)})
      raise InvalidRequest('Page details are temporarily unavailable.', status_code=503) from None
    finally:
      finished = monotonic()
      timing['wikipedia_details_ms'] = round((finished - started) * 1000, 3)
      if finished - started > 1:
        _wikipedia_paused_until = max(_wikipedia_paused_until, finished + WIKIPEDIA_COOLDOWN_SECONDS)
  finally:
    _wikipedia_slot.release()


def _fetch_wikipedia_details(page_ids, wikipedia_base):
  params = {
      'action': 'query',
      'format': 'json',
      'pageids': '|'.join(map(str, page_ids)),
      'prop': 'pageimages|pageterms',
      'piprop': 'thumbnail',
      'pithumbsize': 160,
      'pilimit': WIKIPEDIA_BATCH_SIZE,
      'wbptterms': 'description',
  }
  # Wikimedia requires an identifying User-Agent with a reachable contact.
  # https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy
  headers = {
      'User-Agent': 'Six Degrees of Wikipedia/1.0 (https://www.sixdegreesofwikipedia.com/; wenger.jacob@gmail.com)',
  }
  response = requests.get(wikipedia_base + '/w/api.php', params=params, headers=headers,
                          allow_redirects=False, timeout=Timeout(total=10, connect=5))
  response.raise_for_status()
  payload = response.json()
  query = payload.get('query') if isinstance(payload, dict) else None
  pages = query.get('pages') if isinstance(query, dict) else None
  if not isinstance(pages, dict):
    raise ValueError('Invalid MediaWiki response')

  details = {}
  for page_id in page_ids:
    page = pages.get(str(page_id))
    if not isinstance(page, dict) or 'missing' in page:
      continue
    fields = {}
    thumbnail = page.get('thumbnail')
    thumbnail_url = thumbnail.get('source') if isinstance(thumbnail, dict) else None
    if isinstance(thumbnail_url, str) and thumbnail_url.startswith(
        ('https://upload.wikimedia.org/', 'https://thumb.wikimedia.org/')):
      fields['thumbnailUrl'] = thumbnail_url
    terms = page.get('terms')
    description = terms.get('description') if isinstance(terms, dict) else None
    if isinstance(description, list) and description and isinstance(description[0], str) and description[0]:
      fields['description'] = description[0][0].upper() + description[0][1:]
    details[page_id] = fields
  return details


def is_str(val):
  """Returns whether or not the provided value is a string type.

  Args:
    val: The value to check.

  Returns:
    bool: Whether or not the provided value is a string type.
  """
  return isinstance(val, str)


def is_positive_int(val):
  """Returns whether or not the provided value is a positive integer type.

  Args:
    val: The value to check.

  Returns:
    bool: Whether or not the provided value is a positive integer type.
  """
  return val and isinstance(val, int) and val > 0


def validate_page_id(page_id):
  """Validates the provided value is a valid page ID.

  Args:
    page_id: The page ID to validate.

  Returns:
    None

  Raises:
    ValueError: If the provided page ID is invalid.
  """
  if not is_positive_int(page_id):
    raise ValueError((
        'Invalid page ID "{0}" provided. Page ID must be a positive integer.'.format(page_id)
    ))


def validate_page_title(page_title):
  """Validates the provided value is a valid page title.

  Args:
    page_title: The page title to validate.

  Returns:
    None

  Raises:
    ValueError: If the provided page title is invalid.
  """
  if not page_title or not is_str(page_title):
    raise ValueError((
        'Invalid page title "{0}" provided. Page title must be a non-empty string.'.format(
            page_title)
    ))


class InvalidRequest(Exception):
  """Wrapper class for building invalid request error responses."""
  status_code = 400

  def __init__(self, message, status_code=None, payload=None):
    Exception.__init__(self)
    self.message = message
    if status_code is not None:
      self.status_code = status_code
    self.payload = payload

  def to_dict(self):
    result = dict(self.payload or ())
    result['error'] = self.message
    return result
