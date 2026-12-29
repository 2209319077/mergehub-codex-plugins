import base64
import hashlib
import json
import os
import pathlib
import secrets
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
        self.store = browser_login.SessionStore(pathlib.Path(tmp.name))
        self.store.mac = False
        self.token = secrets.token_urlsafe()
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
                    result = dict(tokenName="satoken", tokenValue=owner.token, expiresIn=600, username="tester")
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
        for context in [patch.dict(os.environ, {}, clear=True), patch.object(server, "BROWSER_STORE", self.store),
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
            self.assertNotIn(self.token, r.read().decode())
        return self.call("mergehub_login_status", waitSeconds=1)["status"]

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
