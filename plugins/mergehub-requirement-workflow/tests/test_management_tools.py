import contextlib
import http.server
import importlib.util
import io
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('management_server', ROOT / 'scripts/mcp_server.py')
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


class ManagementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.requests = []
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self):
                body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                payload = json.loads(body) if body else None
                cls.requests.append((self.command, self.path, self.headers.get('satoken'), payload))
                if self.path.endswith('markdown-export'):
                    result = '# 上线单\n完整内容'.encode()
                else:
                    value = {'id': 9, 'title': '原标题', 'description': '保留描述', 'notes': '保留备注',
                             'projectId': 2, 'projectIds': [2], 'status': 'draft', 'revision': 3, 'requirementIds': [41],
                             'members': [{'id': 5, 'userId': 3, 'roleType': 'backend_dev', 'roleName': '后端'}],
                             'branchPipelines': [{'projectRepositoryId': 6, 'branchName': 'release/a', 'pipelineUrl': 'https://example.com/1'}]}
                    if self.path == '/api/users/options':
                        value = [{'id': 3, 'username': 'test', 'displayName': '测试用户', 'enabled': True}]
                    if self.command == 'GET' and self.path == '/api/release-orders':
                        value = [value]
                    result = json.dumps(value if self.command == 'GET' else payload).encode()
                self.send_response(204 if self.command == 'DELETE' else 200)
                self.end_headers()
                if self.command != 'DELETE':
                    self.wfile.write(result)

            do_GET = do_POST = do_PUT = do_DELETE = respond
        cls.http = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.http.serve_forever, daemon=True)
        cls.thread.start()
        cls.credentials = {'apiBaseUrl': f'http://127.0.0.1:{cls.http.server_port}', 'tokenValue': 'test-only-token'}

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        cls.thread.join()

    def setUp(self):
        self.requests.clear()

    def call(self, name, **args):
        with contextlib.redirect_stderr(io.StringIO()):
            return server.handle_request({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                          'params': {'name': name, 'arguments': {**self.credentials, **args}}})

    def test_management_routes_authentication_and_empty_delete(self):
        cases = [
            ('list_requirements', {}, 'GET', '/api/requirements'),
            ('get_requirement', {'requirementId': 9}, 'GET', '/api/requirements/9'),
            ('create_requirement', {'data': {'title': '新需求'}}, 'POST', '/api/requirements'),
            ('update_requirement_members', {'requirementId': 9, 'data': {'members': []}}, 'PUT', '/api/requirements/9/members'),
            ('publish_requirement', {'requirementId': 9}, 'POST', '/api/requirements/9/publish'),
            ('close_requirement', {'requirementId': 9}, 'POST', '/api/requirements/9/close'),
            ('list_requirement_tasks_for_requirement', {'requirementId': 9}, 'GET', '/api/requirements/9/tasks'),
            ('list_release_orders', {}, 'GET', '/api/release-orders'),
            ('get_release_order', {'releaseOrderId': 9}, 'GET', '/api/release-orders/9'),
            ('create_release_order', {'data': {'title': '新上线单', 'projectId': 2, 'releaseBranch': 'release/a', 'requirementIds': [41], 'hasPreRelease': False}}, 'POST', '/api/release-orders'),
            ('delete_release_order', {'releaseOrderId': 9}, 'DELETE', '/api/release-orders/9'),
            ('submit_release_order_review', {'releaseOrderId': 9}, 'POST', '/api/release-orders/9/submit-review'),
            ('mark_release_order_released', {'releaseOrderId': 9}, 'POST', '/api/release-orders/9/mark-released'),
            ('admin_update_release_order_status', {'releaseOrderId': 9, 'data': {'status': 'rolled_back', 'rollbackReason': '恢复'}}, 'POST', '/api/release-orders/9/admin-status'),
            ('list_release_order_requirements', {'releaseOrderId': 9}, 'GET', '/api/release-orders/9/requirements'),
            ('set_release_order_requirements', {'releaseOrderId': 9, 'data': {'requirementIds': [41, 42], 'revision': 3}}, 'PUT', '/api/release-orders/9/requirements'),
            ('run_release_order_code_check', {'releaseOrderId': 9}, 'POST', '/api/release-orders/9/code-check'),
            ('get_release_order_code_check', {'releaseOrderId': 9}, 'GET', '/api/release-orders/9/code-checks/latest'),
            ('export_release_order_markdown', {'releaseOrderId': 9}, 'GET', '/api/release-orders/9/markdown-export'),
            ('list_projects', {}, 'GET', '/api/projects'),
            ('list_project_repositories', {'projectId': 2}, 'GET', '/api/projects/2/repositories'),
            ('list_users', {}, 'GET', '/api/users'),
            ('list_project_configs', {}, 'GET', '/api/project-configs'),
        ]
        for name, args, method, path in cases:
            with self.subTest(tool=name):
                if name == 'publish_requirement':
                    def parse(response):
                        return json.loads(response['result']['content'][0]['text'])
                    draft = parse(self.call('get_requirement', requirementId=9))
                    preview = parse(self.call('prepare_requirement_publication', requirementId=9, precheck='skipped',
                                              notInvolved=['testing', 'frontend_dev'], draftKey=draft['workflow']['draftKey']))
                    args = {**args, 'confirmed': True, 'confirmationKey': preview['confirmationKey']}
                response = self.call(name, **args)
                self.assertNotIn('error', response)
                self.assertEqual(self.requests[-1][:3], (method, path, 'test-only-token'))
                self.assertEqual(self.requests[-1][3], args.get('data'))
                if name == 'delete_release_order':
                    self.assertTrue(json.loads(response['result']['content'][0]['text'])['success'])
                if name == 'export_release_order_markdown':
                    self.assertEqual(json.loads(response['result']['content'][0]['text'])['markdown'], '# 上线单\n完整内容')

    def test_requirement_partial_update_preserves_members_and_nullable_clear(self):
        self.assertNotIn('error', self.call('update_requirement', requirementId=9, data={'title': '修改', 'documentUrl': None}))
        payload = self.requests[-1][3]
        self.assertEqual(payload['description'], '保留描述')
        self.assertEqual(payload['members'], [{'userId': 3, 'roleType': 'backend_dev', 'roleName': '后端'}])
        self.assertIsNone(payload['documentUrl'])
        self.assertNotIn('id', payload)
        self.assertNotIn('status', payload)

    def test_release_partial_update_preserves_branch_metadata(self):
        self.assertNotIn('error', self.call('update_release_order', releaseOrderId=9, data={'releaseBranch': 'release/b'}))
        payload = self.requests[-1][3]
        self.assertEqual(payload['revision'], 3)
        self.assertNotIn('requirementIds', payload)
        self.assertEqual(payload['notes'], '保留备注')
        self.assertEqual(payload['branchPipelines'], [{'projectRepositoryId': 6, 'branchName': 'release/b', 'pipelineUrl': 'https://example.com/1'}])
        self.assertNotIn('members', payload)

    def test_qa_creation_can_link_requirements_without_dev_fields(self):
        payload = {'title': '测试建单', 'projectId': 2, 'requirementIds': [42]}
        self.assertNotIn('error', self.call('create_release_order', data=payload))
        self.assertEqual(self.requests[-1][3], payload)

    def test_link_update_uses_reviewed_revision(self):
        self.assertIn('error', self.call('update_release_order', releaseOrderId=9, data={'requirementIds': [42]}))
        self.assertIn('error', self.call('set_release_order_requirements', releaseOrderId=9, data={'requirementIds': [42]}))
        self.assertEqual([r[0] for r in self.requests], ['GET'])
        self.assertNotIn('error', self.call('update_release_order', releaseOrderId=9, data={'requirementIds': [41, 42], 'revision': 2}))
        self.assertEqual(self.requests[-1][3]['revision'], 2)
        self.assertEqual(self.requests[-1][3]['requirementIds'], [41, 42])

    def test_missing_release_never_writes(self):
        self.assertIn('error', self.call('update_release_order', releaseOrderId=99, data={'title': '修改'}))
        self.assertEqual([r[0] for r in self.requests], ['GET'])

    def test_invalid_inputs_never_reach_backend(self):
        cases = [
            ('publish_requirement', {'requirementId': '../9/close'}),
            ('publish_requirement', {'requirementId': True}),
            ('close_requirement', {'requirementId': 0}),
            ('create_requirement', {'data': {'title': ' '}}),
            ('create_requirement', {'data': {'title': '新需求', 'unknown': True}}),
            ('create_requirement', {'data': {'title': '新需求', 'members': [{'userId': 1}]}}),
            ('update_requirement_members', {'requirementId': 9, 'data': {}}),
            ('set_release_order_requirements', {'releaseOrderId': 9, 'data': {'requirementIds': [-1], 'revision': 3}}),
            ('create_release_order', {'data': {'title': '新上线单'}}),
            ('create_release_order', {'data': {'title': '新上线单', 'projectIds': []}}),
        ]
        for name, args in cases:
            with self.subTest(tool=name):
                self.assertIn('error', self.call(name, **args))
        self.assertEqual(self.requests, [])

    def test_http_error_is_reported_without_retry(self):
        import urllib.error
        with patch.object(server, 'request_json', side_effect=urllib.error.HTTPError('http://localhost', 403, 'Forbidden', {}, None)) as request:
            result = self.call('close_requirement', requirementId=9)
        self.assertIn('403', result['error']['message'])
        self.assertEqual(request.call_count, 1)

    def test_installed_manifest_starts_from_plugin_root(self):
        import subprocess
        config = json.loads((ROOT / '.mcp.json').read_text())['mcpServers']['mergehub_requirement_workflow']
        command = [config['command']] + [arg.replace('${PLUGIN_ROOT}', str(ROOT)) for arg in config['args']]
        result = subprocess.run(command, cwd=config['cwd'].replace('${PLUGIN_ROOT}', str(ROOT)),
                                input=json.dumps({'id': 1, 'method': 'tools/list'}) + '\n',
                                text=True, capture_output=True, check=True, timeout=10)
        self.assertIn('create_release_order', {tool['name'] for tool in json.loads(result.stdout)['result']['tools']})

    def test_tools_list_has_management_schemas_and_annotations(self):
        result = server.handle_request({'id': 1, 'method': 'tools/list'})['result']['tools']
        tools = {tool['name']: tool for tool in result}
        self.assertTrue(tools['get_requirement']['annotations']['readOnlyHint'])
        self.assertTrue(tools['delete_release_order']['annotations']['destructiveHint'])
        self.assertIn('members', tools['create_requirement']['inputSchema']['properties']['data']['properties'])
        self.assertIn('start_development_run', tools)


if __name__ == '__main__':
    unittest.main()
