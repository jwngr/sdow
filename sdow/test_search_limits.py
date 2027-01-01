"""Search request and Wikipedia enrichment boundaries."""
import concurrent.futures
import os
import runpy
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from sdow import helpers
from sdow.database import Database, _connect_searches_database
from sdow.rust_search import RustSearchError


class SearchLimitsTest(unittest.TestCase):
    def setUp(self):
        # Load the real routes without opening a graph or caching a mock server
        # in sys.modules for the packed graph integration tests.
        self.database = mock.Mock(wikipedia_base='https://en.wikipedia.org')
        self.database.sdow_conn.execute.return_value.fetchall.return_value = []
        with mock.patch('sdow.database.Database', return_value=self.database):
            server = runpy.run_module('sdow.server')
        self.client = server['app'].test_client()
        self.database.fetch_page.side_effect = lambda title: (2 if title == 'B' else 1, title, False)
        self.database.compute_shortest_paths.return_value = []

    def test_overridden_dataset_disables_manifest_fallback(self):
        for variable in ('SDOW_GRAPH_PATH', 'SDOW_DATABASE'):
            with self.subTest(variable=variable), mock.patch.dict(os.environ, {variable: '/different/file'}), \
                    mock.patch('sdow.database.Database', return_value=self.database), \
                    mock.patch('sdow.logging_utils.dataset_date', return_value=None) as lookup:
                runpy.run_module('sdow.server')
                self.assertFalse(lookup.call_args.kwargs['allow_manifest'])

    def test_worker_deadlines_expose_timeout_code(self):
        for message, expected in [('Rust search deadline exceeded', 'timeout'),
                                  ('Rust search queue deadline exceeded', 'timeout'),
                                  ('Rust search queue is full', None)]:
            with self.subTest(message=message):
                self.database.compute_shortest_paths.side_effect = RustSearchError(message)
                response = self.client.post('/paths', json={'source': 'A', 'target': 'B'})
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json.get('code'), expected)

    def test_body_boundary_with_and_without_content_length(self):
        body = b'{"source":"A","target":"B"}'.ljust(4096)
        streamed = {'CONTENT_LENGTH': '', 'wsgi.input_terminated': True}
        for overrides in ({}, streamed, {**streamed, 'HTTP_TRANSFER_ENCODING': 'chunked'}):
            with self.subTest(overrides=overrides):
                def post(data):
                    return self.client.post('/paths', data=data, content_type='application/json',
                                            environ_overrides=overrides, headers={'Origin': 'https://example.org'})

                self.assertEqual(post(body).status_code, 200)
                self.database.reset_mock()
                rejected = post(body + b' ')
                self.assertEqual(rejected.status_code, 413)
                self.assertIn('error', rejected.json)
                self.assertEqual(rejected.headers['Access-Control-Allow-Origin'], 'https://example.org')
                self.database.fetch_page.assert_not_called()

    def test_fully_escaped_titles_fit(self):
        title = r'\u0041' * 255
        body = f'{{"source":"{title}","target":"{title}"}}'
        response = self.client.post('/paths', data=body, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.database.fetch_page.call_args_list, [mock.call('A' * 255)] * 2)

    def test_excessive_json_nesting_is_a_client_error(self):
        body = '[' * 1500 + ']' * 1500
        response = self.client.post('/paths', data=body, content_type='application/json')
        self.assertEqual(response.status_code, 400)
        self.database.fetch_page.assert_not_called()

    def test_title_size_uses_trimmed_utf8_bytes(self):
        title = '猫' * 85
        response = self.client.post('/paths', json={'source': f' {title} ', 'target': ' B '})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.database.fetch_page.call_args_list, [mock.call(title), mock.call('B')])

    def test_invalid_titles_rejected_before_either_lookup(self):
        for field in ('source', 'target'):
            for value in ('A' * 256, '猫' * 85 + 'a', '  ', '\ud800', None, 42):
                with self.subTest(field=field, value=value):
                    body = {'source': 'A', 'target': 'B', field: value}
                    response = self.client.post('/paths', json=body)
                    self.assertEqual(response.status_code, 400)
                    self.assertIn('error', response.json)
        self.database.fetch_page.assert_not_called()

    @mock.patch('sdow.helpers.requests.get')
    def test_paths_use_only_local_pages(self, get):
        paths = [[1, i, 2] for i in range(3, 104)]
        self.database.compute_shortest_paths.return_value = paths
        self.database.fetch_page_titles.side_effect = lambda ids: {i: f'Local {i}' for i in ids}
        response = self.client.post('/paths', json={'source': 'A', 'target': 'B'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['paths'], paths)
        self.assertEqual(set(response.json['pages']), {str(i) for i in range(1, 104)})
        self.assertEqual(response.json['pages']['1'], {
            'title': 'Local 1', 'url': 'https://en.wikipedia.org/wiki/Local_1',
        })
        self.database.insert_result.assert_called_once()
        get.assert_not_called()

    def test_search_timings_include_history_and_serialization_without_request_values(self):
        self.database.compute_shortest_paths.return_value = [[1, 2]]
        self.database.fetch_page_titles.return_value = {1: 'A', 2: 'B'}
        with self.assertLogs(level='INFO') as logs:
            response = self.client.post('/paths', json={'source': 'A', 'target': 'B'})
        self.assertEqual(response.status_code, 200)
        timing = next(record.msg for record in logs.records if record.msg.get('event') == 'search_timing')
        for field in ('history_write_ms', 'response_json_ms', 'response_finalize_ms', 'page_ids_ms'):
            self.assertIsInstance(timing[field], (int, float))
            self.assertGreaterEqual(timing[field], 0)
        self.assertNotIn('A', timing.values())
        self.assertNotIn('B', timing.values())

    def test_failed_history_write_returns_unavailable_without_search_results(self):
        self.database.insert_result.side_effect = sqlite3.OperationalError('busy')
        with self.assertLogs(level='INFO') as logs:
            response = self.client.post('/paths', json={'source': 'A', 'target': 'B'})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('paths', response.json)
        self.assertNotIn('busy', response.get_data(as_text=True))
        timing = next(record.msg for record in logs.records if record.msg.get('event') == 'search_timing')
        self.assertGreaterEqual(timing['history_write_ms'], 0)
        self.assertGreaterEqual(timing['response_json_ms'], 0)

    def test_concurrent_successes_commit_one_row_per_request(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = Database.__new__(Database)
        db._history_lock = threading.RLock()
        db.searches_conn = self.enterContext(closing(_connect_searches_database(directory / 'searches.sqlite')))
        schema = Path(__file__).resolve().parents[1] / 'sql/createSearchesTable.sql'
        db.searches_conn.executescript(schema.read_text())
        self.database.insert_result.side_effect = db.insert_result
        self.database.compute_shortest_paths.return_value = [[1, 2]]
        self.database.fetch_page_titles.return_value = {1: 'A', 2: 'B'}

        def search(_):
            with self.client.application.test_client() as client:
                return client.post('/paths', json={'source': 'A', 'target': 'B'}).status_code

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as workers:
            self.assertEqual(list(workers.map(search, range(40))), [200] * 40)
        self.database.compute_shortest_paths.return_value = []
        self.assertEqual(search(0), 200)
        self.assertEqual(self.client.post('/paths', json={}).status_code, 400)
        with closing(sqlite3.connect(directory / 'searches.sqlite')) as reader:
            rows = reader.execute('SELECT source_id,target_id,degrees_count,paths_count FROM searches ORDER BY rowid')
            self.assertEqual(rows.fetchall(), [(1, 2, 1, 1)] * 40 + [(1, 2, None, 0)])

    def test_only_local_health_check_probes_history_and_fails_on_contention(self):
        self.database.check_history_writer.side_effect = sqlite3.OperationalError('locked')
        with self.assertLogs(level='ERROR'):
            response = self.client.get('/ok', base_url='http://127.0.0.1:8000')
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('X-Sdow-History-Probe', response.headers)
        self.assertEqual(self.client.get('/ok', base_url='https://example.org').status_code, 200)
        self.database.check_history_writer.assert_called_once_with()

    def test_only_direct_loopback_readiness_advertises_history_probe(self):
        header = 'X-Sdow-History-Probe'
        direct = self.client.get('/ok', base_url='http://127.0.0.1:8000')
        self.assertEqual(direct.headers[header], 'supported')
        public = self.client.get('/ok', headers={'Host': 'example.org'})
        self.assertNotIn(header, public.headers)
        proxied = self.client.get('/ok', base_url='http://127.0.0.1:8000',
                                  headers={'X-Forwarded-For': '192.0.2.10'})
        self.assertNotIn(header, proxied.headers)
        remote = self.client.get('/ok', base_url='http://127.0.0.1:8000',
                                 environ_overrides={'REMOTE_ADDR': '192.0.2.10'})
        self.assertNotIn(header, remote.headers)

    def test_direct_loopback_probe_reports_its_own_history_commit(self):
        header = 'X-Sdow-History-Probe'

        def probe():
            return self.client.post('/paths', json={'source': 'A', 'target': 'B'}, headers={header: '1'})

        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        history = directory / 'searches.sqlite'
        schema = Path(__file__).resolve().parents[1] / 'sql/createSearchesTable.sql'
        reader = self.enterContext(closing(sqlite3.connect(history)))
        reader.executescript(schema.read_text())
        db = Database.__new__(Database)
        db._history_lock = threading.RLock()
        db.searches_conn = self.enterContext(closing(_connect_searches_database(history)))
        # Exercise failed COMMIT in the rollback journal fallback mode.
        db.searches_conn.execute('PRAGMA journal_mode=DELETE')
        self.database.insert_result.side_effect = db.insert_result

        # Hold a reader open to block SQLite COMMIT while allowing INSERT.
        reader.execute('BEGIN')
        reader.execute('SELECT COUNT(*) FROM searches').fetchone()
        with self.assertLogs(level='ERROR'):
            blocked_commit = probe()
        reader.rollback()

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as worker:
            with db._history_lock, self.assertLogs(level='ERROR'):
                busy_writer = worker.submit(probe).result(timeout=2)
        for reply in (blocked_commit, busy_writer):
            self.assertEqual(reply.headers[header], 'failed')
            self.assertEqual(reply.status_code, 503)
            self.assertNotIn('paths', reply.json)
        self.assertEqual(reader.execute('SELECT COUNT(*) FROM searches').fetchone(), (0,))

        self.assertEqual(probe().headers[header], 'written')
        self.assertEqual(reader.execute('SELECT source_id, target_id FROM searches').fetchall(), [(1, 2)])

    def test_history_probe_acknowledgment_is_absent_from_regular_and_proxied_searches(self):
        header = 'X-Sdow-History-Probe'
        for headers, addr in (({}, '127.0.0.1'),
                              ({header: '1'}, '192.0.2.10'),
                              ({header: '1', 'X-Forwarded-For': '192.0.2.10'}, '127.0.0.1')):
            with self.subTest(headers=headers, addr=addr):
                reply = self.client.post('/paths', json={'source': 'A', 'target': 'B'}, headers=headers,
                                         environ_overrides={'REMOTE_ADDR': addr})
                self.assertEqual(reply.status_code, 200)
                self.assertNotIn(header, reply.headers)

    @mock.patch('sdow.helpers.requests.get')
    def test_detail_request_limits(self, get):
        for ids in (None, [], [1] * 51, ['1'], [True], [0], [-1], [2**32], [1.5]):
            with self.subTest(ids=ids):
                self.assertEqual(self.client.post('/details', json={'ids': ids}).status_code, 400)
        self.assertEqual(self.client.post('/details', json={'ids': [1], 'extra': 'x' * 4096}).status_code, 413)
        get.assert_not_called()

    @mock.patch.dict(os.environ, {'SDOW_OFFLINE': '1'})
    @mock.patch('sdow.helpers.requests.get')
    def test_details_offline(self, get):
        with self.assertLogs(level='INFO') as logs:
            response = self.client.post('/details', json={'ids': [1]})
        self.assertEqual(response.json, {'pages': {}})
        timing = logs.records[-1].msg
        self.assertEqual(timing['event'], 'wikipedia_details_timing')
        self.assertEqual(timing['wikipedia_batches'], 0)
        self.assertNotIn('wikipedia_details_ms', timing)
        get.assert_not_called()
        self.database.insert_result.assert_not_called()

    @mock.patch.object(helpers, '_wikipedia_next_start', 0)
    @mock.patch.object(helpers, '_wikipedia_paused_until', 0)
    @mock.patch.dict(os.environ, {'SDOW_OFFLINE': '0'})
    @mock.patch('sdow.helpers.requests.get')
    def test_details_include_only_requested_optional_fields(self, get):
        get.return_value.json.return_value = {'query': {'pages': {
            '1': {'title': 'Moved', 'terms': {'description': ['description']},
                  'thumbnail': {'source': 'https://thumb.wikimedia.org/example.jpg'}},
            '2': {'missing': ''},
            '4': {'terms': {'description': ['unrequested']}},
        }}}
        with self.assertLogs(level='INFO') as logs:
            response = self.client.post('/details', json={'ids': [1, 1, 2, 3]})
        self.assertEqual(response.status_code, 200)
        timing = logs.records[-1].msg
        self.assertEqual(timing['wikipedia_batches'], 1)
        self.assertGreaterEqual(timing['wikipedia_details_ms'], 0)
        self.assertEqual(timing['page_count'], 3)
        self.assertEqual(response.json, {'pages': {'1': {
            'description': 'Description', 'thumbnailUrl': 'https://thumb.wikimedia.org/example.jpg',
        }}})
        self.assertEqual(get.call_args.kwargs['params']['pageids'], '1|2|3')
        user_agent = get.call_args.kwargs['headers']['User-Agent']
        self.assertTrue(user_agent.startswith('Six Degrees of Wikipedia/'))
        self.assertIn('@', user_agent)
        self.assertFalse(get.call_args.kwargs['allow_redirects'])
        self.assertEqual(get.call_args.kwargs['timeout'].total, 10)
        self.database.insert_result.assert_not_called()

    @mock.patch.object(helpers, '_wikipedia_next_start', 0)
    @mock.patch.object(helpers, '_wikipedia_paused_until', 0)
    @mock.patch.dict(os.environ, {'SDOW_OFFLINE': '0'})
    @mock.patch('sdow.helpers.requests.get')
    def test_busy_and_throttled_details_do_not_queue(self, get):
        import requests

        with helpers._wikipedia_slot:
            self.assertEqual(self.client.post('/details', json={'ids': [1]}).status_code, 503)
        get.assert_not_called()

        response = requests.Response()
        response.status_code = 429
        response.headers['Retry-After'] = '120'
        get.return_value.raise_for_status.side_effect = requests.HTTPError(response=response)
        with self.assertLogs(level='INFO') as logs:
            self.assertEqual(self.client.post('/details', json={'ids': [1]}).status_code, 503)
            self.assertGreater(helpers._wikipedia_paused_until - helpers.monotonic(), 100)
            self.assertEqual(self.client.post('/details', json={'ids': [2]}).status_code, 503)
        timings = [record.msg for record in logs.records
                   if record.msg['event'] == 'wikipedia_details_timing']
        self.assertEqual([timing['wikipedia_batches'] for timing in timings], [1, 0])
        self.assertIn('wikipedia_details_ms', timings[0])
        self.assertNotIn('wikipedia_details_ms', timings[1])
        get.assert_called_once()

    @mock.patch.object(helpers, '_wikipedia_next_start', 0)
    @mock.patch.object(helpers, '_wikipedia_paused_until', 0)
    @mock.patch.dict(os.environ, {'SDOW_OFFLINE': '0'})
    @mock.patch('sdow.helpers.requests.get')
    def test_slow_success_tells_next_request_when_to_retry(self, get):
        now = 100.0
        get.return_value.json.return_value = {'query': {'pages': {}}}

        def wikipedia_reply(*args, **kwargs):
            nonlocal now
            now += 1.25
            return get.return_value

        get.side_effect = wikipedia_reply
        with mock.patch.object(helpers, 'monotonic', side_effect=lambda: now):
            self.assertEqual(self.client.post('/details', json={'ids': [1]}).status_code, 200)
            paused = self.client.post('/details', json={'ids': [2]})
            self.assertEqual(paused.status_code, 503)
            self.assertEqual(paused.json['retryAfterMs'], 5000)
            get.assert_called_once()
            now += paused.json['retryAfterMs'] / 1000
            self.assertEqual(self.client.post('/details', json={'ids': [2]}).status_code, 200)
        self.assertEqual(get.call_count, 2)
