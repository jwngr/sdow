"""
Helper classes and methods.
"""

import logging
import os
from time import monotonic
from urllib.parse import quote

import requests
from urllib3.util import Timeout

from sdow.logging_utils import safe_error


WIKIPEDIA_API_URL = 'https://en.wikipedia.org/w/api.php'
# Match the MediaWiki page query limit so each request covers a full batch.
WIKIPEDIA_BATCH_SIZE = 50
# Size this just above the largest batch counts in successful searches.
# Fast responses could otherwise let a large result generate excessive traffic.
MAX_WIKIPEDIA_BATCHES = 40
# Allow for the slow end of observed enrichment times, but leave room for
# graph search and response delivery within the proxy timeout.
WIKIPEDIA_BUDGET_SECONDS = 10
# Fall back early when we cannot connect so a stalled handshake doesn't
# consume the time reserved for fetching details.
WIKIPEDIA_CONNECT_TIMEOUT_SECONDS = 5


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


def fetch_wikipedia_pages_info(page_ids, database, timings=None):
  """Fetch page details, reusing one connection for sequential batches."""
  if os.environ.get('SDOW_OFFLINE') == '1':
    return local_pages_info(page_ids, database)

  # Keep cookies and connection state local to this search. Gunicorn can
  # run searches for different users and wikis on concurrent threads.
  with requests.Session() as session:
    return _fetch_remote_pages(page_ids, database, timings, session)


def _fetch_remote_pages(page_ids, database, timings, session):
  pages_info = {}
  deadline = monotonic() + WIKIPEDIA_BUDGET_SECONDS
  for index, batch_start in enumerate(range(0, len(page_ids), WIKIPEDIA_BATCH_SIZE)):
    remaining = deadline - monotonic()
    if index >= MAX_WIKIPEDIA_BATCHES or remaining <= 0:
      if timings is not None:
        timings['wikipedia_limit'] = 'batch_count' if index >= MAX_WIKIPEDIA_BATCHES else 'time'
      pages_info.update(local_pages_info(page_ids[batch_start:], database))
      break

    batch = page_ids[batch_start:batch_start + WIKIPEDIA_BATCH_SIZE]
    query_params = {
        'action': 'query',
        'format': 'json',
        'pageids': '|'.join(batch),
        'prop': 'info|pageimages|pageterms',
        'inprop': 'url|displaytitle',
        'piprop': 'thumbnail',
        'pithumbsize': 160,
        'pilimit': WIKIPEDIA_BATCH_SIZE,
        'wbptterms': 'description',
    }

    # Identify this client as per Wikipedia API guidelines.
    # https://www.mediawiki.org/wiki/API:Main_page#Identifying_your_client
    headers = {
        'User-Agent': 'Six Degrees of Wikipedia/1.0 (https://www.sixdegreesofwikipedia.com/; wenger.jacob@gmail.com)',
    }

    try:
      base = getattr(database, 'wikipedia_base', None)
      api_url = base + '/w/api.php' if isinstance(base, str) else WIKIPEDIA_API_URL
      if timings is not None:
        timings['wikipedia_batches'] = index + 1
      # Share the remaining time across connect and read. Socket timeouts
      # bound inactivity, so check elapsed time again before each batch.
      timeout = Timeout(total=remaining, connect=WIKIPEDIA_CONNECT_TIMEOUT_SECONDS)
      req = session.get(api_url, params=query_params, headers=headers, allow_redirects=False, timeout=timeout)
      req.raise_for_status()
      payload = req.json()
      query = payload.get('query') if isinstance(payload, dict) else None
      pages_result = query.get('pages') if isinstance(query, dict) else None
      if not isinstance(pages_result, dict):
        raise ValueError('Empty MediaWiki API response')
      if any(not isinstance(page, dict) or ('missing' not in page and ('title' not in page or 'fullurl' not in page)) for page in pages_result.values()):
        raise ValueError('Malformed MediaWiki API response')
    except (requests.RequestException, ValueError) as error:
      reason = ('timeout' if isinstance(error, requests.Timeout) else
                'connection_failed' if isinstance(error, requests.ConnectionError) else
                'http_error' if isinstance(error, requests.HTTPError) else
                'request_failed' if isinstance(error, requests.RequestException) else 'invalid_response')
      logging.warning({'event': 'wikipedia_details_unavailable', 'reason': reason, **safe_error(error)})
      pages_info.update(local_pages_info(page_ids[batch_start:], database))
      return pages_info

    requested = {int(value) for value in batch}
    for page_id, page in pages_result.items():
      try:
        page_id = int(page_id)
      except (TypeError, ValueError):
        continue
      if page_id not in requested:
        continue

      if 'missing' in page:
        # If the page has been deleted since the current Wikipedia database dump, fetch the page
        # title from the SDOW database and create the (albeit broken) URL.
        page_title = database.fetch_page_title(page_id)
        pages_info[page_id] = {
            'id': page_id,
            'title': page_title,
            'url': (base if isinstance(base, str) else 'https://en.wikipedia.org') + '/wiki/' + quote(page_title.replace(' ', '_'), safe='/():')
        }
      else:
        pages_info[page_id] = {
            'title': page['title'],
            'url': page['fullurl']
        }

        thumbnail = page.get('thumbnail')
        thumbnail_url = thumbnail.get('source') if isinstance(thumbnail, dict) else None
        if thumbnail_url:
          pages_info[page_id]['thumbnailUrl'] = thumbnail_url

        terms = page.get('terms')
        description = terms.get('description', []) if isinstance(terms, dict) else []
        if isinstance(description, list) and description and isinstance(description[0], str) and description[0]:
          pages_info[page_id]['description'] = description[0][0].upper() + description[0][1:]

    missing = [page_id for page_id in batch if int(page_id) not in pages_info]
    if missing:
      pages_info.update(local_pages_info(missing, database))

  return pages_info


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
