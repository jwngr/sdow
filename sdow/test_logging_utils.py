import json
import logging
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from flask import Flask
from google.cloud.logging_v2.handlers.handlers import CloudLoggingFilter, CloudLoggingHandler
from google.cloud.logging_v2.resource import Resource

from sdow.logging_utils import RemoveRequestMetadata, dataset_date, deployment_versions, safe_error


class LoggingPrivacyTest(unittest.TestCase):
    def test_dataset_date_requires_matching_graph_and_valid_date(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            versions = {'graph_sha256': 'b' * 64}
            self.assertIsNone(dataset_date(data, versions))
            with sqlite3.connect(':memory:') as metadata:
                metadata.execute('CREATE TABLE packed_source_info (dump_date TEXT)')
                metadata.execute("INSERT INTO packed_source_info VALUES ('20250101')")
                self.assertEqual(dataset_date(data, {}, metadata), '2025-01-01')
            manifest = data / 'manifest.json'
            manifest.write_text(json.dumps({'graph_sha256': 'b' * 64, 'source': {'date': '20261201'}}))
            self.assertEqual(dataset_date(data, versions), '2026-12-01')
            self.assertIsNone(dataset_date(data, versions, allow_manifest=False))
            self.assertIsNone(dataset_date(data, {'graph_sha256': 'c' * 64}))
            self.assertIsNone(dataset_date(data, {}))
            manifest.write_text(json.dumps({'graph_sha256': 'b' * 64, 'source': {'date': '20261301'}}))
            self.assertIsNone(dataset_date(data, versions))

    def test_google_filter_cannot_infer_http_or_trace_metadata(self):
        app = Flask(__name__)
        with app.test_request_context('/private-path?search=private-query', headers={
                'User-Agent': 'private-agent', 'X-Cloud-Trace-Context': 'f' * 32 + '/1;o=1'}):
            record = logging.LogRecord('test', logging.ERROR, __file__, 1, 'test', (), None)
            record.http_request = {'requestUrl': 'https://example.invalid/private'}
            record.trace = 'private-trace'
            RemoveRequestMetadata().filter(record)
            CloudLoggingFilter(project='project').filter(record)
            self.assertEqual(record._http_request, {})
            self.assertIsNone(record._trace)
            self.assertIsNone(record._span_id)
            self.assertFalse(record._trace_sampled)

    def test_cloud_handler_sends_no_request_data(self):
        app = Flask(__name__)
        client = mock.Mock(project='project')
        client._handlers = set()
        transport = mock.Mock()
        handler = CloudLoggingHandler(client, resource=Resource(type='global', labels={}),
                                      transport=lambda *args, **kwargs: transport)
        handler.filters.insert(0, RemoveRequestMetadata())
        with app.test_request_context('/sensitivepath?search=sensitivequery', headers={'User-Agent': 'sensitiveagent'}):
            record = logging.LogRecord('test', logging.INFO, __file__, 1, {'event': 'no_path_found'}, (), None)
            handler.handle(record)
        sent = transport.send.call_args
        self.assertEqual(sent.args[1], {'event': 'no_path_found'})
        self.assertEqual(sent.kwargs['http_request'], {})
        self.assertIsNone(sent.kwargs['trace'])
        self.assertNotIn('sensitivepath', str(sent))
        self.assertNotIn('sensitivequery', str(sent))
        self.assertNotIn('sensitiveagent', str(sent))
        handler.close()

    def test_versions_are_only_valid_artifact_digests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / 'data'
            data.mkdir()
            (root / '.ready').write_text(json.dumps({'digests': {'app': 'a' * 64, 'graph': 'b' * 64}}))
            self.assertEqual(deployment_versions(data), {'app_sha256': 'a' * 64, 'graph_sha256': 'b' * 64})
            with mock.patch.dict('os.environ', SDOW_APP_SHA256='c' * 64):
                self.assertEqual(deployment_versions(data), {'app_sha256': 'c' * 64, 'graph_sha256': 'b' * 64})
            (root / '.ready').write_text(json.dumps({'digests': {'app': 'not-a-digest', 'graph': 'b' * 64}}))
            self.assertEqual(deployment_versions(data), {'graph_sha256': 'b' * 64})
            (root / '.ready').write_text('invalid')
            self.assertEqual(deployment_versions(data), {})

    def test_error_details_do_not_include_exception_message(self):
        try:
            raise ValueError('https://example.invalid/private?secret=private-value')
        except ValueError as error:
            details = safe_error(error)
        self.assertEqual(details['error_type'], 'ValueError')
        self.assertNotIn('private', str(details))
        self.assertNotIn('example.invalid', str(details))


if __name__ == '__main__':
    unittest.main()
