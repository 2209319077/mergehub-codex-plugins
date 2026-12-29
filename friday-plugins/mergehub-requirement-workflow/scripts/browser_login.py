"""Browser consent for MergeHub. The browser only returns a one-use PKCE code."""
import base64
import ctypes
import hashlib
import http.server
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Do not forward authentication headers or POST bodies to a different origin.
open_request = urllib.request.build_opener(NoRedirect()).open


def origin(value):
    url = urllib.parse.urlsplit(value or "")
    if (not url.hostname or url.username is not None or url.password is not None or
            url.path not in ("", "/") or url.query or url.fragment or
            not re.fullmatch(r"[a-zA-Z0-9._:\[\]-]+", url.netloc) or
            url.port == 0 or (url.scheme != "https" and not (
                url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost", "::1")))):
        raise ValueError("Use an HTTPS MergeHub origin without a path, or HTTP on localhost.")
    return f"{url.scheme}://{url.netloc.lower()}"


def keychain(account, operation, payload=None):
    """Access only this plugin's own generic password item, without shell arguments."""
    security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    service = b"mergehub-requirement-workflow.browser"
    item, data, size = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_uint32()
    key = (None, len(service), service, len(account), account)
    status = security.SecKeychainFindGenericPassword(
        *key, ctypes.byref(size), ctypes.byref(data), ctypes.byref(item))
    if status == -25300:  # errSecItemNotFound
        if operation != "save":
            return None
        status = security.SecKeychainAddGenericPassword(*key, len(payload), payload, None)
    elif status == 0:
        try:
            if operation == "read":
                return ctypes.string_at(data, size.value)
            if operation == "save":
                status = security.SecKeychainItemModifyAttributesAndData(item, None, len(payload), payload)
            else:
                status = security.SecKeychainItemDelete(item)
        finally:
            security.SecKeychainItemFreeContent(None, data)
            ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation").CFRelease(item)
    if status:
        raise RuntimeError(f"MergeHub Keychain access failed ({status}).")


class SessionStore:
    def __init__(self, directory):
        self.path = directory / "browser-session.json"
        self.account = hashlib.sha256(os.fsencode(self.path.resolve())).hexdigest().encode("ascii")
        self.mac = sys.platform == "darwin"

    def read(self):
        if self.mac:
            value = keychain(self.account, "read")
            return json.loads(value) if value else None
        if self.path.exists():
            if self.path.is_symlink() or self.path.stat().st_mode & 0o077:
                raise ValueError("Insecure MergeHub session file permissions.")
            return json.loads(self.path.read_bytes())
        return None

    def save(self, session):
        payload = json.dumps(session).encode("utf-8")
        if self.mac:
            keychain(self.account, "save", payload)
            return
        if os.name != "posix":
            raise ValueError("Browser session storage requires macOS or a POSIX system.")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as file:
            file.write(payload)
        os.replace(file.name, self.path)

    def clear(self):
        if self.mac:
            keychain(self.account, "delete")
        else:
            self.path.unlink(missing_ok=True)


def info(session):
    if not session:
        return {"status": "disconnected"}
    status = "connected" if session["expiresAt"] > time.time() else "expired"
    return {"status": status, **{k: session[k] for k in ("apiBaseUrl", "webBaseUrl", "username", "expiresAt")}}


class Callback(http.server.BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def log_message(self, *args):
        pass  # Callback queries must never appear in logs or the MCP stream.

    def do_GET(self):
        login = self.server.login
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        if (login.done.is_set() or time.monotonic() >= login.deadline or
                self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}" or
                url.path != "/mergehub/callback" or query.get("state") != [login.state]):
            self.send_error(400)
            return
        code = query.get("code", [""])[0]
        if query.get("error") == ["denied"]:
            login.finish("cancelled")
            message = "已取消授权。"
        elif re.fullmatch(r"[A-Za-z0-9_-]{43}", code):
            try:
                login.exchange(code)
                message = "连接成功。请关闭此页，返回 Friday。"
            except Exception:
                login.finish("failed")
                message = "授权未完成，请返回 Friday 重新连接。"
        else:
            self.send_error(400)
            return
        body = ('<!doctype html><meta charset="utf-8"><title>MergeHub</title>'
                '<main style="font:18px system-ui;text-align:center;margin-top:25vh">'
                '<h2>MergeHub</h2>' + message + '</main>').encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)


class BrowserLogin:
    def __init__(self, store, api, web):
        self.store = store
        self.api, self.web = origin(api), origin(web)
        self.verifier = secrets.token_urlsafe(32)
        self.state = secrets.token_urlsafe(32)
        self.done = threading.Event()
        self.deadline = time.monotonic() + 300
        self.result = {"status": "pending", "apiBaseUrl": self.api, "message": "请在本机浏览器核对账号并确认授权。"}

    def start(self):
        server = http.server.HTTPServer(("127.0.0.1", 0), Callback)
        self.port = server.server_port
        server.login = self
        server.timeout = 0.5
        digest = hashlib.sha256(self.verifier.encode("ascii")).digest()
        params = urllib.parse.urlencode({
            "port": self.port, "api": self.api, "state": self.state,
            "challenge": base64.urlsafe_b64encode(digest).decode("ascii").rstrip("="),
        })
        threading.Thread(target=self.listen, args=(server,), daemon=True).start()
        try:
            if not webbrowser.open(self.web + "/#/plugin-connect?" + params, new=2):
                raise RuntimeError("Could not open the local browser.")
        except Exception:
            self.finish("failed")
            raise RuntimeError("请在运行插件的电脑上设置默认浏览器后重试。") from None
        return self.result

    def listen(self, server):
        with server:
            while not self.done.is_set() and time.monotonic() < self.deadline:
                server.handle_request()
            if not self.done.is_set():
                self.finish("timeout")

    def finish(self, status):
        self.result = {"status": status, "apiBaseUrl": self.api}
        self.done.set()

    def exchange(self, code):
        body = json.dumps({"code": code, "port": self.port, "verifier": self.verifier}).encode()
        request = urllib.request.Request(self.api + "/api/auth/plugin/exchange", body,
                                         {"Content-Type": "application/json"})
        with open_request(request, timeout=15) as response:
            value = json.load(response)
        session = {k: value[k] for k in ("tokenName", "tokenValue", "username")}
        session.update(apiBaseUrl=self.api, webBaseUrl=self.web, expiresAt=int(time.time()) + value["expiresIn"])
        self.store.save(session)
        self.result = info(session)
        self.done.set()
