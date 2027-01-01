
import os.path
import hashlib
import logging
import re
import sqlite3
import threading
import time
import weakref
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache, wraps
from pathlib import Path

import sdow.helpers as helpers
from sdow.packed_graph import PackedGraph
from sdow.title_hash import register_title_hash, require_title_index


def synchronized(method):
  @wraps(method)
  def wrapped(self, *args, **kwargs):
    with self._lock:
      return method(self, *args, **kwargs)
  return wrapped


def synchronized_history(method):
  @wraps(method)
  def wrapped(self, *args, **kwargs):
    # Serialize the shared connection. Fail closed if a stalled writer
    # would otherwise tie up every request thread.
    if not self._history_lock.acquire(timeout=1):
      raise sqlite3.OperationalError('search history writer is busy')
    try:
      return method(self, *args, **kwargs)
    finally:
      self._history_lock.release()
  return wrapped


def _connect_searches_database(path):
  """Use durable commits and allow brief contention with other processes."""
  conn = sqlite3.connect(path, check_same_thread=False, timeout=0)
  try:
    # FULL sync keeps a successful history probe tied to a durable commit.
    conn.execute('PRAGMA synchronous=FULL')
    try:
      conn.execute('PRAGMA journal_mode=WAL').fetchone()
    except sqlite3.OperationalError as error:
      # Another process may be holding a read/write transaction while this
      # worker starts. Keep its existing mode and let startup proceed.
      if (getattr(error, 'sqlite_errorcode', 0) & 0xff) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        raise
      logging.warning({'event': 'history_wal_setup_busy'})
    conn.execute('PRAGMA busy_timeout=200')
    return conn
  except BaseException:
    conn.close()
    raise


# SQLite reads scattered row IDs serially even in a single IN query.
# Share a bounded pool across requests and leave small lookups on the main cursor.
_TITLE_READERS = 8
_TITLE_POOL = ThreadPoolExecutor(max_workers=_TITLE_READERS, thread_name_prefix='page-titles')


def _title_rows(cursor, ids):
  placeholders = ','.join('?' for _ in ids)
  return cursor.execute('SELECT id, title FROM pages WHERE id IN (' + placeholders + ')', ids).fetchall()


def _read_title_batch(readers, uri, ids):
  # Each pool thread reuses its own read-only connection for this dataset.
  # Only cleanup may run on a different thread when the database goes away.
  if not hasattr(readers, 'connection'):
    reader = sqlite3.connect(uri, uri=True, check_same_thread=False)
    try:
      reader.execute('PRAGMA cache_size=-256')  # 256 KiB per reader
    except BaseException:
      reader.close()
      raise
    weakref.finalize(readers, reader.close)
    readers.connection = reader
  return _title_rows(readers.connection.cursor(), ids)


def _cache_title(cache, page_id, title):
  cache[page_id] = title
  cache.move_to_end(page_id)
  if len(cache) > 32768:
    cache.popitem(last=False)


class Database(object):

  def __init__(self, sdow_database, searches_database, graph_path):
    if not os.path.isfile(sdow_database):
      raise IOError('Specified SQLite file "{0}" does not exist.'.format(sdow_database))

    if not os.path.isfile(searches_database):
      raise IOError('Specified SQLite file "{0}" does not exist.'.format(searches_database))

    self.sdow_conn = sqlite3.connect(sdow_database, check_same_thread=False)
    register_title_hash(self.sdow_conn)
    self.searches_conn = _connect_searches_database(searches_database)

    self.sdow_cursor = self.sdow_conn.cursor()
    self.searches_cursor = self.searches_conn.cursor()

    self.wikipedia_base = 'https://en.wikipedia.org'
    if not graph_path:
      self.sdow_conn.close()
      self.searches_conn.close()
      raise ValueError('A packed graph is required')
    try:
      graph = PackedGraph(graph_path)
    except BaseException:
      self.sdow_conn.close()
      self.searches_conn.close()
      raise
    try:
      columns = {row[1] for row in self.sdow_conn.execute('PRAGMA table_info(packed_graph_info)')}
      if not {'nodes', 'edges'}.issubset(columns):
        raise ValueError('Packed graph metadata is missing')
      hash_column = 'sha256' if 'sha256' in columns else 'NULL'
      info = self.sdow_conn.execute('SELECT nodes, edges, ' + hash_column + ' FROM packed_graph_info').fetchall()
      if len(info) != 1 or info[0][:2] != (graph.nodes, graph.edges):
        raise ValueError('Packed graph and metadata do not match')
      dataset_columns = {row[1] for row in self.sdow_conn.execute('PRAGMA table_info(packed_dataset_info)')}
      if dataset_columns:
        datasets = self.sdow_conn.execute('SELECT wiki FROM packed_dataset_info').fetchall()
        if len(datasets) != 1 or not isinstance(datasets[0][0], str) or not re.fullmatch(r'[a-z0-9_]+wiki', datasets[0][0]):
          raise ValueError('Packed dataset has an invalid wiki identifier')
        self.wikipedia_base = 'https://' + datasets[0][0][:-4].replace('_', '-') + '.wikipedia.org'
      self._compact_pages = 'target_id' in {row[1] for row in self.sdow_conn.execute('PRAGMA table_info(pages)')}
      if self._compact_pages:
        require_title_index(self.sdow_conn)
      self._has_unicode_title_keys = self.sdow_conn.execute(
          "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'unicode_title_keys'"
      ).fetchone() is not None
      if os.environ.get('SDOW_VERIFY_GRAPH') == '1':
        if not info[0][2]:
          raise ValueError('Packed graph metadata has no checksum; rebuild the artifact to verify it')
        with open(graph_path, 'rb') as graph_file:
          if hashlib.file_digest(graph_file, 'sha256').hexdigest() != info[0][2]:
            raise ValueError('Packed graph checksum does not match metadata')
    except BaseException:
      graph.close()
      self.sdow_conn.close()
      self.searches_conn.close()
      raise
    try:
      from sdow.rust_search import RustSearch
      executable = os.environ.get('SDOW_RUST_SEARCH_BINARY')
      if not executable:
        raise ValueError('Set SDOW_RUST_SEARCH_BINARY to the Rust worker executable')
      self.rust_search = RustSearch(executable, graph_path, graph.nodes,
                                        int(os.environ.get('SDOW_RUST_SEARCH_WORKERS', '1')))
    except BaseException:
      graph.close()
      self.sdow_conn.close()
      self.searches_conn.close()
      raise
    graph.close()
    self._lock = threading.RLock()
    self._history_lock = threading.RLock()
    self._title_cache = OrderedDict()
    self._title_readers = threading.local()
    self._title_uri = Path(sdow_database).resolve().as_uri() + '?mode=ro'
    # Packed metadata is immutable for the lifetime of this Database.
    self.fetch_page = lru_cache(maxsize=8192)(self.fetch_page)

  @synchronized
  def fetch_page(self, page_title):
    """Returns the ID and title of the non-redirect page corresponding to the provided title,
    handling titles with incorrect capitalization as well as redirects.

    Args:
      page_title: The title of the page to fetch.

    Returns:
      (int, str, bool): A tuple containing the page ID, title, and whether or not a redirect was
      followed.
      OR
      None: If no page exists.

    Raises:
      ValueError: If the provided page title is invalid.
    """
    helpers.validate_page_title(page_title)
    sanitized_page_title = page_title.strip().replace(' ', '_')

    def readable(title):
      return title.strip().replace('_', ' ')

    def resolved(page_id, title, redirected):
      # The graph response includes its endpoints. Remember the title we
      # already read here so fetch_page_titles does not fetch it a second time.
      _cache_title(self._title_cache, page_id, title.replace('_', ' '))
      return (page_id, readable(title), redirected)

    # Hash narrows candidates; NOCASE is still required to reject collisions.
    if self._compact_pages:
      query = "SELECT id, title, is_redirect FROM pages WHERE {} AND (is_redirect = 0 OR target_id IS NOT NULL) ORDER BY id"
      title_match = 'title_hash(title) = title_hash(?1) AND title = ?1 COLLATE NOCASE'
    else:
      query = """SELECT id, title, is_redirect FROM pages WHERE {} AND
                 (is_redirect = 0 OR EXISTS (SELECT 1 FROM redirects WHERE source_id = pages.id)) ORDER BY id"""
      title_match = 'title = ?1 COLLATE NOCASE'
    results = self.sdow_cursor.execute(query.format(title_match), (sanitized_page_title,)).fetchall()
    if not results and self._has_unicode_title_keys:
      folded_title = sanitized_page_title.casefold()
      results = self.sdow_cursor.execute(query.format(f'''id IN (
          SELECT id FROM pages WHERE {title_match}
          UNION ALL
          SELECT page_id FROM unicode_title_keys WHERE title_key = ?1
      )'''), (folded_title,)).fetchall()

    if not results:
      raise ValueError(
          'Invalid page title {0} provided. Page title does not exist.'.format(page_title))

    for current_page_id, current_page_title, current_page_is_redirect in results:
      if current_page_title == sanitized_page_title and not current_page_is_redirect:
        return resolved(current_page_id, current_page_title, False)

    for current_page_id, current_page_title, current_page_is_redirect in results:
      if not current_page_is_redirect:
        return resolved(current_page_id, current_page_title, False)

    if self._compact_pages:
      query = 'SELECT target.id, target.title FROM pages source JOIN pages target ON target.id = source.target_id WHERE source.id = ?'
    else:
      query = 'SELECT target_id, title FROM redirects INNER JOIN pages ON pages.id = target_id WHERE source_id = ?;'
    query_bindings = (results[0][0],)
    self.sdow_cursor.execute(query, query_bindings)

    result = self.sdow_cursor.fetchone()

    # Reject a redirect if its target page is missing from the metadata.
    if not result:
      raise ValueError(
          'Invalid page title {0} provided. Page title does not exist.'.format(page_title))

    return resolved(result[0], result[1], True)

  @synchronized
  def fetch_page_title(self, page_id):
    """Returns the page title corresponding to the provided page ID.

    Args:
      page_id: The page ID whose title to fetch.

    Returns:
      str: The page title corresponding to the provided page ID.

    Raises:
      ValueError: If the provided page ID is invalid or does not exist.
    """
    helpers.validate_page_id(page_id)

    return self.fetch_page_titles((page_id,))[page_id]

  @synchronized
  def fetch_page_titles(self, page_ids):
    """Fetch local page titles in batches while preserving missing-ID errors."""
    ids = list(dict.fromkeys(page_ids))
    for page_id in ids:
      helpers.validate_page_id(page_id)
    titles = {}
    cache = self._title_cache
    missing = []
    for page_id in ids:
      if page_id in cache:
        titles[page_id] = cache[page_id]
        cache.move_to_end(page_id)
      else:
        missing.append(page_id)
    for start in range(0, len(missing), 500):
      batch = missing[start:start + 500]
      if len(batch) < 24:
        rows = _title_rows(self.sdow_cursor, batch)
      else:
        # Keep nearby IDs on the same reader. Only this thread updates the cache.
        batch.sort()
        size = (len(batch) + _TITLE_READERS - 1) // _TITLE_READERS
        futures = [_TITLE_POOL.submit(_read_title_batch, self._title_readers, self._title_uri,
                                      batch[i:i + size])
                   for i in range(0, len(batch), size)]
        rows = (row for future in futures for row in future.result())
      titles.update((page_id, title.replace('_', ' ')) for page_id, title in rows)
    for page_id in ids:
      if page_id not in titles:
        raise ValueError('Invalid page ID "{0}" provided. Page ID does not exist.'.format(page_id))
    for page_id in missing:
      _cache_title(cache, page_id, titles[page_id])
    return titles

  def compute_shortest_paths(self, source_page_id, target_page_id, timings=None):
    """Returns a list of page IDs indicating the shortest path between the source and target pages.

    Note: the provided page IDs must correspond to non-redirect pages, but that check is not made
    for performance reasons.

    Args:
      source_page_id: The ID corresponding to the page at which to start the search.
      target_page_id: The ID corresponding to the page at which to end the search.

    Returns:
      list(list(int)): A list of integer lists corresponding to the page IDs indicating the shortest path
        between the source and target page IDs.

    Raises:
      ValueError: If either of the provided page IDs are invalid.
    """
    helpers.validate_page_id(source_page_id)
    helpers.validate_page_id(target_page_id)

    return self.rust_search.search(source_page_id, target_page_id, timings=timings)

  def check_history_writer(self):
    """Retry a transient lock once before failing the periodic health check."""
    try:
      self._probe_history()
    except sqlite3.OperationalError:
      time.sleep(0.15)
      self._probe_history()

  @synchronized_history
  def _probe_history(self):
    self.searches_conn.execute('BEGIN IMMEDIATE')
    try:
      # Validate the insert shape and permissions without adding a row.
      self.searches_conn.execute(
          'INSERT INTO searches SELECT 0, 0, 0, NULL, 0, CURRENT_TIMESTAMP WHERE 0')
    finally:
      self.searches_conn.rollback()

  @synchronized_history
  def insert_result(self, search):
    """Inserts a new search result into the searches table.

    Args:
      results: A dictionary containing search information.

    Returns: 
      None
    """
    paths_count = len(search['paths'])

    degrees_count = len(search['paths'][0]) - 1 if paths_count else None

    # A stable statement can be reused by sqlite's prepared statement cache.
    query = 'INSERT INTO searches VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)'
    try:
      values = (search['source_id'], search['target_id'], search['duration'], degrees_count, paths_count)
      if self.searches_conn.execute(query, values).rowcount != 1:
        raise sqlite3.IntegrityError('Search history insert did not write one row')
      self.searches_conn.commit()
    except BaseException:
      # A failed commit can leave SQLite's transaction open. Clear it before
      # this shared connection is used by a later request.
      self.searches_conn.rollback()
      raise
