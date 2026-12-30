import base64
import gc
import hashlib
import io
import json
import os
import pathlib
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import browser_login
import mcp_server as server


class LoginTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(gc.collect)  # Release SQLite handles before Windows removes the test directory.
        self.store = browser_login.SessionStore(pathlib.Path(tmp.name))
        self.store.mac = False
        if sys.platform == "win32":
            self.assertTrue(self.store.windows)
            self.addCleanup(self.store.clear)  # Dedicated random temporary directory, never the user's target.
        self.token = secrets.token_urlsafe()
        self.username = "tester"
        self.requests = []
        self.exchanges = []
        owner = self

        class Api(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                owner.requests.append((self.path, self.headers.get("satoken")))
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/wrong-target")
                    self.end_headers()
                    return
                if self.path == "/api/auth/plugin/exchange":
                    data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    owner.exchanges.append(data)
                    result = dict(tokenName="satoken", tokenValue=owner.token, expiresIn=600, username=owner.username)
                else:
                    result = []
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())

            do_GET = do_POST

        self.api = HTTPServer(("127.0.0.1", 0), Api)
        threading.Thread(target=self.api.serve_forever, daemon=True).start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)
        self.origin = f"http://127.0.0.1:{self.api.server_port}"
        env = {k: v for k, v in os.environ.items() if not k.startswith("MERGEHUB_")}
        env["NO_PROXY"] = "127.0.0.1,localhost"
        for context in [patch.dict(os.environ, env, clear=True), patch.object(server, "BROWSER_STORE", self.store),
                        patch.object(server, "active_login", None), patch.object(server, "DATA_DIR", pathlib.Path(tmp.name)),
                        patch.object(server, "DB_PATH", pathlib.Path(tmp.name) / "test.sqlite")]:
            context.start()
            self.addCleanup(context.stop)

    def call(self, name, **args):
        response = server.handle_request({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
        self.assertNotIn(self.token, json.dumps(response))
        self.assertNotIn("error", response)
        return json.loads(response["result"]["content"][0]["text"])

    def start(self):
        with patch.object(browser_login.webbrowser, "open", return_value=True) as launched:
            self.assertEqual(self.call("login_mergehub", apiBaseUrl=self.origin)["status"], "pending")
            url = urllib.parse.urlsplit(launched.call_args.args[0])
        self.params = dict(urllib.parse.parse_qsl(url.fragment.split("?")[1]))
        self.assertEqual(self.params["api"], self.origin)
        self.assertNotIn("verifier", self.params)
        self.callback = f"http://127.0.0.1:{self.params['port']}/mergehub/callback?"

    def finish(self, **fields):
        with urllib.request.urlopen(self.callback + urllib.parse.urlencode(fields), timeout=3) as r:
            self.page = r.read().decode()
            self.assertNotIn(self.token, self.page)
        self.result = self.call("mergehub_login_status", waitSeconds=1)
        return self.result["status"]

    def test_login_reuse_sync_and_logout(self):
        self.start()
        code = secrets.token_urlsafe(32)
        with self.assertRaises(urllib.error.HTTPError):
            self.finish(state="wrong", code=code)
        self.assertEqual(self.exchanges, [])
        self.assertEqual(self.finish(state=self.params["state"], code=code), "connected")
        exchange, = self.exchanges
        self.assertEqual(exchange["port"], int(self.params["port"]))
        self.assertEqual(exchange["code"], code)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(exchange["verifier"].encode()).digest()).decode().rstrip("=")
        self.assertEqual(self.params["challenge"], challenge)
        if self.store.windows:
            self.assertFalse(self.store.path.exists())
        else:
            self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.call("mergehub_login_status")["username"], "tester")
        self.call("list_requirement_tasks")
        self.call("list_requirements")
        self.call("record_work_item", summary="test", projectName="demo")
        self.call("sync_to_mergehub")
        self.assertEqual(self.call("logout_mergehub")["status"], "disconnected")
        self.assertEqual(self.requests, [("/api/auth/plugin/exchange", None), ("/api/codex/tasks/my", self.token),
                                         ("/api/requirements", self.token), ("/api/daily-report-items/ingest", self.token),
                                         ("/api/auth/logout", self.token)])
        self.assertIsNone(self.store.read())

    @unittest.skipUnless(sys.platform == "win32", "Requires the Windows Credential Manager")
    def test_native_windows_session_survives_mcp_restart(self):
        self.username = "测试账号"
        self.start()
        self.assertEqual(self.finish(state=self.params["state"], code=secrets.token_urlsafe(32)), "connected")
        env = dict(os.environ, MERGEHUB_REQUIREMENT_WORKFLOW_DIR=str(self.store.path.parent),
                   PYTHONIOENCODING="cp1252")
        def query(name):
            message = {"id": 1, "method": "tools/call", "params": {"name": name, "arguments": {}}}
            result = subprocess.run([sys.executable, "-B", server.__file__], env=env,
                                    input=(json.dumps(message) + "\n").encode(), capture_output=True,
                                    check=True, timeout=15)
            self.assertNotIn(self.token.encode(), result.stdout + result.stderr)
            return json.loads(json.loads(result.stdout)["result"]["content"][0]["text"])

        self.assertEqual(query("mergehub_login_status")["username"], self.username)
        self.assertEqual(query("logout_mergehub")["status"], "disconnected")
        self.assertIsNone(self.store.read())
        self.assertFalse(self.store.path.exists())
        self.assertEqual(self.requests[-1], ("/api/auth/logout", self.token))

    def test_windows_session_is_scoped_to_directory_and_never_uses_a_file(self):
        credentials = {}
        self.username = "测试账号"
        api = browser_login.windows_credentials
        with patch.object(self.store, "windows", True), patch.object(api, "read", side_effect=credentials.get), \
                patch.object(api, "save", side_effect=credentials.__setitem__), \
                patch.object(api, "clear", side_effect=credentials.pop):
            self.start()
            self.assertEqual(self.finish(state=self.params["state"], code=secrets.token_urlsafe(32)), "connected")
            other = browser_login.SessionStore(self.store.path.parent / "other")
            other.windows = True
            self.assertIsNone(other.read())
            restored = browser_login.SessionStore(self.store.path.parent)
            restored.windows = True
            self.assertEqual(restored.read()["username"], self.username)
            self.assertEqual(restored.read()["tokenValue"], self.token)
            self.assertNotIn(str(self.store.path.parent), self.store.target)
            self.assertEqual(self.call("logout_mergehub")["status"], "disconnected")
            self.assertIsNone(restored.read())
            self.assertFalse(self.store.path.exists())
            self.assertFalse(credentials)

    def test_save_failure_revokes_new_session_and_redacts_diagnostics(self):
        self.start()
        code = secrets.token_urlsafe(32)
        verifier = server.active_login.verifier
        with patch.object(self.store, "windows", True), \
                patch.object(browser_login.windows_credentials, "save", side_effect=OSError(self.token)):
            self.assertEqual(self.finish(state=self.params["state"], code=code), "failed")
        self.assertEqual(self.requests, [("/api/auth/plugin/exchange", None), ("/api/auth/logout", self.token)])
        self.assertEqual(self.result["errorCode"], "session_save_failed")
        self.assertIn("Windows 凭据管理器", self.result["message"])
        self.assertIn(self.result["message"], self.page)
        for secret in (code, verifier, self.params["state"], self.token):
            self.assertNotIn(secret, self.page + json.dumps(self.result))
        self.assertFalse(self.store.path.exists())

    def test_exchange_errors_are_actionable_and_do_not_echo_server_data(self):
        for error, expected in (
            (urllib.error.HTTPError(self.origin, 401, self.token, {}, None), "authorization_rejected"),
            (urllib.error.HTTPError(self.origin, 403, self.token, {}, None), "access_denied"),
            (urllib.error.HTTPError(self.origin, 502, self.token, {}, None), "exchange_http_error"),
            (urllib.error.URLError(ssl.SSLError(self.token)), "tls_error"),
            (urllib.error.URLError(TimeoutError(self.token)), "exchange_timeout"),
            (urllib.error.URLError(self.token), "network_error"),
            (RuntimeError(self.token), "exchange_failed"),
        ):
            with self.subTest(expected=expected), patch.object(browser_login, "open_request", side_effect=error):
                self.start()
                self.assertEqual(self.finish(state=self.params["state"], code=secrets.token_urlsafe(32)), "failed")
                self.assertEqual(self.result["errorCode"], expected)
                self.assertIn(self.result["message"], self.page)
        for data in (self.token, '{"expiresIn":0}', '[]'):
            with patch.object(browser_login, "open_request", return_value=io.BytesIO(data.encode())):
                self.start()
                self.assertEqual(self.finish(state=self.params["state"], code=secrets.token_urlsafe(32)), "failed")
                self.assertEqual(self.result["errorCode"], "invalid_response")
        self.assertIsNone(self.store.read())

    def test_corrupt_credential_requires_explicit_cleanup(self):
        api = browser_login.windows_credentials
        with patch.object(self.store, "windows", True), patch.object(api, "read", return_value=self.token.encode()), \
                patch.object(api, "clear") as remove:
            for name in ("mergehub_login_status", "login_mergehub"):
                self.assertEqual(self.call(name)["errorCode"], "session_read_failed")
            remove.assert_not_called()
            remove.side_effect = OSError(self.token)
            self.assertEqual(self.call("logout_mergehub")["errorCode"], "session_clear_failed")
            remove.reset_mock(side_effect=True)
            self.assertEqual(self.call("logout_mergehub")["status"], "disconnected")
            remove.assert_called_once_with(self.store.target)
        self.assertFalse(self.requests)

    def test_delete_failure_cannot_report_disconnected(self):
        self.start()
        self.assertEqual(self.finish(state=self.params["state"], code=secrets.token_urlsafe(32)), "connected")
        with patch.object(self.store, "clear", side_effect=OSError(self.token)):
            result = self.call("logout_mergehub")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["errorCode"], "session_clear_failed")

    def test_browser_launch_failure_is_safe(self):
        with patch.object(browser_login.webbrowser, "open", side_effect=OSError(self.token)):
            result = self.call("login_mergehub", apiBaseUrl=self.origin)
        self.assertEqual(result["errorCode"], "browser_unavailable")
        self.assertEqual(self.call("mergehub_login_status"), result)

    def test_cancel(self):
        self.start()
        self.assertEqual(self.finish(state=self.params["state"], error="denied"), "cancelled")
        self.assertFalse(self.requests)
        self.assertIsNone(self.store.read())

    def test_never_forward_session_or_follow_redirects(self):
        self.start()
        self.finish(state=self.params["state"], code=secrets.token_urlsafe(32))
        for site in ("https://example.org", self.origin + "/other", "http://example.org", "https://user@host"):
            with self.assertRaises(ValueError):
                server.require_runtime_credentials({"apiBaseUrl": site})
        self.assertEqual(server.require_runtime_credentials({"tokenName": "Other"})[1], {"satoken": self.token})
        with patch.object(time, "time", return_value=time.time() + 700):
            with self.assertRaisesRegex(ValueError, "login_mergehub"):
                server.require_runtime_credentials({})
        with self.assertRaises(urllib.error.HTTPError):
            server.request_json("GET", self.origin + "/redirect", {"satoken": self.token})
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[-1][0], "/redirect")

    def test_pending_login_blocks_previous_account_and_environment_switch(self):
        self.start()
        with self.assertRaisesRegex(ValueError, "mergehub_login_status"):
            server.require_runtime_credentials({})
        with self.assertRaises(ValueError):
            server.tool_login_mergehub({"apiBaseUrl": "https://another.example.com"})
        self.assertEqual(self.finish(state=self.params["state"], error="denied"), "cancelled")

    def test_browser_connection_is_bound_to_its_origin(self):
        self.start()
        self.finish(state=self.params["state"], code=secrets.token_urlsafe(32))
        with patch.dict(os.environ, {"MERGEHUB_API_BASE_URL": "https://other.example.com"}):
            self.assertEqual(server.require_runtime_credentials({})[0], self.origin)
            with self.assertRaises(ValueError):
                server.require_runtime_credentials({"apiBaseUrl": "https://other.example.com"})

    def test_tools_keep_business_requirements(self):
        for name, tool in server.TOOLS.items():
            if name != "configure_mergehub":
                self.assertNotIn("tokenValue", tool["schema"].get("required", []), name)
                self.assertNotIn("apiBaseUrl", tool["schema"].get("required", []), name)
        self.assertEqual(server.TOOLS["update_requirement"]["schema"]["required"], ["requirementId", "data"])
