"""Search request and Wikipedia enrichment boundaries."""
import os
import runpy
import unittest
from unittest import mock

from sdow import helpers


class SearchLimitsTest(unittest.TestCase):
    def setUp(self):
        # Load the real routes without opening a graph or caching a mock server
        # in sys.modules for the packed graph integration tests.
        self.database = mock.Mock(wikipedia_base='https://en.wikipedia.org')
        with mock.patch('sdow.database.Database', return_value=self.database):
            server = runpy.run_module('sdow.server')
        self.client = server['app'].test_client()
        self.database.fetch_page.side_effect = lambda title: (2 if title == 'B' else 1, title, False)
        self.database.compute_shortest_paths.return_value = []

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

    @mock.patch.dict(os.environ, {'SDOW_OFFLINE': '0'})
    @mock.patch('sdow.helpers.requests.Session.get')
    def test_enrichment_limits_keep_paths_and_completed_details(self, get):
        self.database.compute_shortest_paths.return_value = [[1, i, 2] for i in range(3, 104)]
        self.database.fetch_page_titles.side_effect = lambda ids: {i: f'Local {i}' for i in ids}

        def remote_batch(url, params, **kwargs):
            response = mock.Mock()
            pages = {i: {'title': f'Remote {i}', 'fullurl': '/' + i} for i in params['pageids'].split('|')}
            response.json.return_value = {'query': {'pages': pages}}
            return response

        get.side_effect = remote_batch
        for reason, batches, elapsed in [('batch_count', 2, 6), ('time', 3, 10)]:
            with self.subTest(reason=reason), mock.patch.object(helpers, 'MAX_WIKIPEDIA_BATCHES', batches), \
                    mock.patch.object(helpers, 'monotonic', side_effect=[0, 0, 4, elapsed]), \
                    mock.patch('logging.info') as log:
                get.reset_mock()
                response = self.client.post('/paths', json={'source': 'A', 'target': 'B'})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json['paths'], self.database.compute_shortest_paths.return_value)
                pages = response.json['pages']
                self.assertEqual(set(pages), {str(i) for i in range(1, 104)})
                self.assertEqual(sum(p['title'].startswith('Local ') for p in pages.values()), 3)
                self.assertEqual([call.kwargs['timeout'].total for call in get.call_args_list], [10, 6])
                timing = log.call_args.args[0]
                self.assertEqual(timing['wikipedia_batches'], 2)
                self.assertEqual(timing['wikipedia_limit'], reason)
