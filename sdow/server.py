
import time
import logging
import os
import google.cloud.logging

from flask_cors import CORS
from flask_compress import Compress
from flask import Flask, request, jsonify, g
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from sdow.database import Database
from sdow.rust_search import RustSearchError
from sdow.helpers import InvalidRequest, WIKIPEDIA_BATCH_SIZE, fetch_wikipedia_details, local_pages_info
from sdow.logging_utils import RemoveRequestMetadata, dataset_date, deployment_versions, safe_error


data_dir = os.environ.get('SDOW_DATA_DIR', '.')
metadata_path = os.path.join(data_dir, 'metadata.sqlite')
searches_path = os.path.join(data_dir, 'searches.sqlite')
graph_path = os.path.join(data_dir, 'graph.bin')
versions = deployment_versions(data_dir)
database = Database(sdow_database=os.environ.get('SDOW_DATABASE', metadata_path),
                    searches_database=os.environ.get('SDOW_SEARCHES_DATABASE', searches_path),
                    graph_path=os.environ.get('SDOW_GRAPH_PATH', graph_path))
active_dataset_date = dataset_date(
    data_dir, versions, database.sdow_conn,
    allow_manifest=(os.path.realpath(os.environ.get('SDOW_DATABASE', metadata_path)) == os.path.realpath(metadata_path)
                    and os.path.realpath(os.environ.get('SDOW_GRAPH_PATH', graph_path)) == os.path.realpath(graph_path)))

app = Flask(__name__)

# Leave room for fully escaped titles and JSON formatting while bounding the
# data buffered and decoded before a search can be validated.
app.config['MAX_CONTENT_LENGTH'] = 4 * 1024
# Match MediaWiki's byte limit for article titles in the dump. A character
# count would allow longer lookup keys for titles containing multibyte text.
MAX_TITLE_BYTES = 255

app.json.sort_keys = False
app.json.compact = True

HISTORY_PROBE_HEADER = 'X-Sdow-History-Probe'


# Gunicorn entry point.
def load_app(environment='dev'):
  if environment == 'prod':
    print('[INFO] Starting app in production mode with remote logging enabled...')
    logging_client = google.cloud.logging.Client()
    handler = logging_client.get_default_handler()
    # Run before Google's filter infers metadata from the active Flask request.
    handler.filters.insert(0, RemoveRequestMetadata())
    google.cloud.logging.handlers.setup_logging(handler)

  return app


@app.errorhandler(500)
@app.errorhandler(Exception)
def unhandled_exception_handler(error):
  logging.error({'event': 'internal_server_error', **safe_error(error)})

  return jsonify({
      'error': 'An unexpected internal server error occurred. Please try again.'
  }), 500


@app.errorhandler(404)
def route_not_found_handler(error):
  return jsonify({
      'error': 'Route not found: {0} {1}'.format(request.method, request.path)
  }), 404


@app.errorhandler(HTTPException)
def http_exception_handler(error):
  # Preserve status and headers such as Allow for method-not-allowed responses.
  response = error.get_response()
  response.data = app.json.dumps({'error': error.name})
  response.content_type = 'application/json'
  return response


@app.errorhandler(RustSearchError)
def rust_search_error_handler(error):
  reasons = {
      'Rust search deadline exceeded': 'search_timeout',
      'Rust search queue deadline exceeded': 'queue_timeout',
      'Rust search queue is full': 'queue_full',
      'Rust worker memory limit exceeded': 'worker_memory_limit',
      'Rust worker pool memory limit exceeded': 'pool_memory_limit',
      'Rust search response limit exceeded': 'response_limit',
      'Rust worker restart rate limit exceeded': 'restart_limit',
      'Rust graph worker exited during search': 'worker_exited',
  }
  reason = reasons.get(str(error), 'other')
  logging.warning({'event': 'rust_search_unavailable', 'reason': reason,
                   **safe_error(error)})
  response = {'error': 'Search could not be completed within the local resource limits. Please try again.'}
  if reason in ('search_timeout', 'queue_timeout'):
    response['code'] = 'timeout'
  return jsonify(response), 503


@app.errorhandler(InvalidRequest)
def invalid_request_handler(error):
  response = jsonify(error.to_dict())
  response.status_code = error.status_code
  return response


def _direct_loopback():
  return request.remote_addr == '127.0.0.1' and 'X-Forwarded-For' not in request.headers


@app.route('/ok', methods=['GET'])
def ok_endpoint():
  reply = jsonify({
      'timestamp': int(round(time.time() * 1000))
  })
  # nginx forwards the public Host on /ok without setting X-Forwarded-For.
  if _direct_loopback() and request.host == '127.0.0.1:8000':
    try:
      database.check_history_writer()
    except Exception as e:
      logging.error({'event': 'history_probe_failed', **safe_error(e)})
      return reply, 503
    reply.headers[HISTORY_PROBE_HEADER] = 'supported'
  return reply


@app.before_request
def start_request_timing():
  if request.endpoint == 'shortest_paths_route' and request.method == 'POST':
    g.request_started = time.monotonic()
    g.request_timing = {'event': 'search_timing', **versions}
  elif request.endpoint == 'page_details_route' and request.method == 'POST':
    g.request_started = time.monotonic()
    g.request_timing = {'event': 'wikipedia_details_timing', 'wikipedia_batches': 0, **versions}


@app.after_request
def log_request_timing(response):
  timing = getattr(g, 'request_timing', None)
  if timing is None:
    return response
  finished = time.monotonic()
  timing['total_ms'] = round((finished - g.request_started) * 1000, 3)
  handler_finished = getattr(g, 'request_handler_finished', None)
  if handler_finished is not None:
    # Includes Flask response handling and the CORS and compression callbacks.
    timing['response_finalize_ms'] = round((finished - handler_finished) * 1000, 3)
  timing['status_code'] = response.status_code
  if response.status_code >= 400:
    timing['outcome'] = 'error'
  else:
    timing.setdefault('outcome', 'success')
  logging.info(timing)
  return response


# Register these after timing so their after-request callbacks run first.
CORS(app)
Compress(app)


def _request_json():
  limit = app.config['MAX_CONTENT_LENGTH']
  if not request.content_length:
    # A capped stream can end at a valid JSON prefix. Read past the boundary
    # to distinguish an exact fit from a truncated body.
    request.max_content_length = limit + 1
  if len(request.get_data()) > limit:
    raise RequestEntityTooLarge()
  try:
    return request.get_json(silent=True)
  except RecursionError:
    raise InvalidRequest('Request JSON is nested too deeply.') from None


def _search_titles():
  body = _request_json()

  def title(field):
    value = body.get(field) if isinstance(body, dict) else None
    value = value.strip() if isinstance(value, str) else ''
    if not value:
      raise InvalidRequest('Request must contain source and target page titles.')
    try:
      size = len(value.encode('utf-8'))
    except UnicodeEncodeError:
      raise InvalidRequest(f'Invalid Unicode in {field} title.') from None
    if size > MAX_TITLE_BYTES:
      raise InvalidRequest(f'The {field} title exceeds {MAX_TITLE_BYTES} UTF-8 bytes.')
    return value

  return title('source'), title('target')


@app.route('/paths', methods=['POST'])
def shortest_paths_route():
  """Endpoint which returns a list of shortest paths between two Wikipedia pages.

    Args:
      source: The title of the page at which to start the search.
      target: The title of the page at which to end the search.

    Returns:
      dict: A JSON-ified dictionary containing the shortest paths (represented by a list of lists of
            page IDs) and the corresponding pages data (represented by a dictionary of page IDs).

    Raises:
      InvalidRequest: If either of the provided titles correspond to pages which do not exist.
  """
  start_time = time.time()
  source, target = _search_titles()

  # Look up the IDs for each page, including time spent on failed lookups.
  title_started = time.monotonic()
  try:
    try:
      (source_page_id, source_page_title,
       is_source_redirected) = database.fetch_page(source)
    except ValueError:
      raise InvalidRequest(
          'Start page "{0}" does not exist. Please try another search.'.format(source))

    try:
      (target_page_id, target_page_title,
       is_target_redirected) = database.fetch_page(target)
    except ValueError:
      raise InvalidRequest(
          'End page "{0}" does not exist. Please try another search.'.format(target))
  finally:
    g.request_timing['title_lookup_ms'] = round((time.monotonic() - title_started) * 1000, 3)

  paths = database.compute_shortest_paths(source_page_id, target_page_id, timings=g.request_timing)
  g.request_timing['path_count'] = len(paths)

  response = {
      'datasetDate': active_dataset_date,
      'sourcePageTitle': source_page_title,
      'targetPageTitle': target_page_title,
      'isSourceRedirected': is_source_redirected,
      'isTargetRedirected': is_target_redirected,
  }

  if len(paths) == 0:
    logging.info({'event': 'no_path_found', 'duration_ms': round((time.time() - start_time) * 1000),
                  'source_redirected': is_source_redirected, 'target_redirected': is_target_redirected,
                  **versions})
    g.request_timing['outcome'] = 'no_path'
    g.request_timing['page_count'] = 0
    response['paths'] = []
    response['pages'] = []
  else:
    pages_started = time.monotonic()
    page_ids = list(dict.fromkeys(page_id for path in paths for page_id in path))
    g.request_timing['page_count'] = len(page_ids)
    response['paths'] = paths
    g.request_timing['page_ids_ms'] = round((time.monotonic() - pages_started) * 1000, 3)
    titles_started = time.monotonic()
    response['pages'] = local_pages_info(page_ids, database)
    g.request_timing['page_titles_ms'] = round((time.monotonic() - titles_started) * 1000, 3)

  duration = time.time() - start_time
  serialization_started = time.monotonic()
  reply = jsonify(response)
  g.request_timing['response_json_ms'] = round((time.monotonic() - serialization_started) * 1000, 3)

  probe = request.headers.get(HISTORY_PROBE_HEADER) == '1' and _direct_loopback()
  history_started = time.monotonic()
  try:
    database.insert_result({
      'source_id': source_page_id,
      'target_id': target_page_id,
      'duration': duration,
      'paths': paths,
    })
  except Exception as e:
    logging.error({'event': 'history_write_failed', **safe_error(e)})
    failure = jsonify({'error': 'Search history is temporarily unavailable. Please try again.'})
    if probe:
      failure.headers[HISTORY_PROBE_HEADER] = 'failed'
    return failure, 503
  finally:
    g.request_timing['history_write_ms'] = round((time.monotonic() - history_started) * 1000, 3)

  if probe:
    reply.headers[HISTORY_PROBE_HEADER] = 'written'
  g.request_handler_finished = time.monotonic()
  return reply


@app.post('/details')
def page_details_route():
  body = _request_json()
  ids = body.get('ids') if isinstance(body, dict) else None
  if (not isinstance(ids, list) or not 1 <= len(ids) <= WIKIPEDIA_BATCH_SIZE
      or any(type(page_id) is not int or not 0 < page_id < 2**32 for page_id in ids)):
    raise InvalidRequest(f'Request must contain 1 to {WIKIPEDIA_BATCH_SIZE} positive integer page IDs.')
  ids = list(dict.fromkeys(ids))
  g.request_timing['page_count'] = len(ids)
  return jsonify({'pages': fetch_wikipedia_details(ids, database, g.request_timing)})
