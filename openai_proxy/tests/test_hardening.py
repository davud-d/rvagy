"""Local regression tests. Never contact a real provider."""

import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from openai_proxy import server
from openai_proxy.antigravity import AntigravityClient, AntigravityError, ModelInfo
from openai_proxy.tests.test_server import CHAT, request, serve


class HardeningTest(unittest.TestCase):
    def test_modes(self):
        with patch.dict(os.environ, {'OPENAI_UPSTREAM': 'http://localhost:1'}, clear=True), \
                patch.object(server, 'make_server') as make:
            make.return_value.server_address = ('127.0.0.1', 0)
            for flags in ([], ['--mock'], ['--antigravity']):
                server.main(flags + ['--no-log'])
                config = make.call_args.args[2]
                self.assertIsNone(config.upstream)
                self.assertEqual(config.antigravity, flags == ['--antigravity'])
                self.assertFalse(config.log_content or config.text_tools)
            with self.assertRaises(SystemExit):
                server.main(['--mock', '--upstream', 'http://localhost:1'])

    def test_public_binding_needs_auth(self):
        with self.assertRaises(ValueError):
            server.make_server('0.0.0.0', 0, server.Config())

    def test_local_and_upstream_keys_stay_separate(self):
        local, remote = uuid4().hex, uuid4().hex
        with serve(api_key=remote) as target, serve(
            api_key=local, upstream=target, upstream_key=remote, max_rpm=1
        ) as proxy:
            for path in ('/v1/models', '/dashboard/api/overview', '/dashboard/api/requests/old'):
                self.assertEqual(request(proxy, path)[0], 401)
            path = '/v1/chat/completions'
            self.assertEqual(request(proxy, path, CHAT, method='POST')[0], 401)
            headers = {'x-api-key': local}
            self.assertEqual(request(proxy, path, CHAT, method='POST', headers=headers)[0], 200)
            code, response, _ = request(proxy, path, CHAT, method='POST', headers=headers)
            self.assertEqual(code, 429)
            self.assertGreater(int(response['retry-after']), 0)
        with serve(api_key=local) as target, serve(api_key=local, upstream=target) as proxy:
            code, _, _ = request(proxy, '/v1/models', headers={'Authorization': 'Bearer ' + local})
            self.assertEqual(code, 401)

    def test_outbound_headers_exclude_local_authorization(self):
        local = uuid4().hex
        handler = object.__new__(server.Handler)
        config = server.Config(api_key=local, upstream='http://localhost:1')
        handler.server = Mock(state=server.State(config))
        handler.headers = {'authorization': 'Bearer ' + local}
        handler.command = 'GET'
        handler.path = '/v1/models'
        handler._error = Mock()
        with patch.object(server.http.client, 'HTTPConnection') as connection:
            connection.return_value.getresponse.side_effect = OSError('offline')
            handler._proxy(None)
            sent = connection.return_value.request.call_args.kwargs['headers']
            self.assertNotIn('Authorization', sent)

    def test_old_journal_requires_auth_and_content_opt_in(self):
        with tempfile.TemporaryDirectory() as folder:
            path = folder + '/history.jsonl'
            with serve(log_file=path, log_content=True) as prior:
                request(prior, '/v1/chat/completions', CHAT, method='POST')
                row = json.loads(request(prior, '/dashboard/api/overview')[2])['data'][0]
            key = uuid4().hex
            with serve(log_file=path, api_key=key, upstream='http://localhost:1') as proxy:
                url = '/dashboard/api/requests/' + row['id']
                self.assertEqual(request(proxy, url)[0], 401)
                code, _, raw = request(proxy, url, headers={'x-api-key': key})
                self.assertEqual(code, 200)
                self.assertNotIn(b'hello', raw)

    def test_body_limit_and_browser_posts(self):
        with serve() as base:
            with patch.object(server, 'MAX_BODY_BYTES', 2):
                self.assertEqual(request(base, '/v1/chat/completions', CHAT, method='POST')[0], 413)
            self.assertEqual(request(base, '/v1/chat/completions', CHAT, method='POST',
                                     headers={'Origin': 'https://example.org'})[0], 403)

    def test_named_tool_policy(self):
        tools = [{'type': 'function', 'function': {'name': name}} for name in ('lookup', 'preview')]
        body = {'tools': tools, 'tool_choice': {'type': 'function', 'function': {'name': 'preview'}}}
        text = 'Example: <tool_call>{"name":"lookup","arguments":{}}</tool_call>'
        self.assertEqual(server.fallback_tool_calls(body, text), ([], text))
        part = {'functionCall': {'name': 'lookup', 'args': {}}}
        with self.assertRaises(AntigravityError):
            server.checked_tool_calls(body, {'candidates': [{'content': {'parts': [part]}}]})

    def test_early_stream_failure_is_http_error(self):
        client = Mock()
        client.models.return_value = [ModelInfo(CHAT['model'], 'Demo')]
        client.stream.side_effect = AntigravityError('quota', status=429)
        with serve(antigravity_client=client, max_concurrent=1, max_rpm=3) as base:
            for path, payload in [('chat/completions', CHAT), ('messages', dict(CHAT, max_tokens=10)),
                                  ('responses', {'model': CHAT['model'], 'input': 'hello'})]:
                status, headers, raw = request(base, '/v1/' + path, dict(payload, stream=True), method='POST')
                self.assertEqual(status, 429)
                self.assertIn('application/json', headers['content-type'])
                self.assertEqual(json.loads(raw)['error']['message'], 'quota')
            self.assertEqual(client.stream.call_count, 3)
            status, headers, _ = request(base, '/v1/messages', CHAT, method='POST')
            self.assertEqual(status, 429)
            self.assertIn('retry-after', headers)

    def test_concurrency_and_rolling_window(self):
        budget = server.LiveBudget(server.Config(max_concurrent=1, max_rpm=1))
        with patch.object(server.time, 'monotonic', side_effect=[0, 61, 62]):
            self.assertEqual(budget.acquire(), 0)
            self.assertEqual(budget.acquire(), 1)
            budget.slots.release()
            self.assertEqual(budget.acquire(), 0)

    def test_failed_project_lookup_is_not_cached(self):
        client = AntigravityClient(Mock())
        client._post = Mock(side_effect=[(503, b'{}'), (200, b'{"cloudCodeProject":"demo"}')])
        with self.assertRaises(AntigravityError):
            client.ensure_project()
        self.assertEqual(client.ensure_project(), 'demo')
        self.assertEqual(client.ensure_project(), 'demo')
        self.assertEqual(client._post.call_count, 2)

    def test_cached_catalog_expires_and_denials_are_not_hidden(self):
        client = Mock()
        backend = server.AntigravityBackend(client)
        client.models.return_value = [ModelInfo('demo', 'Demo')]
        with patch.object(server.time, 'monotonic', return_value=0):
            backend.models()
        client.models.side_effect = AntigravityError('offline', status=503)
        with patch.object(server.time, 'monotonic', return_value=301):
            self.assertTrue(backend.models())
        with patch.object(server.time, 'monotonic', return_value=601), self.assertRaises(AntigravityError):
            backend.models()
        client.models.side_effect = AntigravityError('denied', status=403)
        with patch.object(server.time, 'monotonic', return_value=301), self.assertRaises(AntigravityError):
            backend.models()
