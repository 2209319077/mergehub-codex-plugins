"""Browser consent for MergeHub. The browser only returns a one-use PKCE code."""
import base64
import ctypes
import hashlib
import html
import http.client
import http.server
import json
import os
import re
import secrets
import socket
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

import windows_credentials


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


class InvalidSession(ValueError):
    """The local data cannot be used, even to call the remote logout endpoint."""


def valid_credentials(value):
    return (isinstance(value, dict) and
            all(isinstance(value.get(k), str) and value[k].strip() and
                "\r" not in value[k] and "\n" not in value[k]
                for k in ("tokenName", "tokenValue", "username")))


def decode_session(payload):
    if payload is None:
        return None
    try:
        session = json.loads(payload)
        if valid_credentials(session) and type(session.get("expiresAt")) is int:
            for key in ("apiBaseUrl", "webBaseUrl"):
                if not isinstance(session.get(key), str) or origin(session[key]) != session[key]:
                    raise ValueError
            return session
    except (ValueError, RecursionError):
        pass
    raise InvalidSession("本机 MergeHub 会话数据损坏。请先断开连接，清除本机会话后重新授权。")


class SessionStore:
    def __init__(self, directory):
        self.path = directory / "browser-session.json"
        path = os.path.normcase(str(self.path.resolve()))
        self.account = hashlib.sha256(os.fsencode(path)).hexdigest().encode("ascii")
        self.mac = sys.platform == "darwin"
        self.windows = sys.platform == "win32" or os.name == "nt"
        self.target = "MergeHub/mergehub-requirement-workflow.browser/" + self.account.decode("ascii")

    def read(self):
        if self.windows:
            return decode_session(windows_credentials.read(self.target))
        if self.mac:
            return decode_session(keychain(self.account, "read"))
        if self.path.exists():
            if self.path.is_symlink() or self.path.stat().st_mode & 0o077:
                raise ValueError("Insecure MergeHub session file permissions.")
            return decode_session(self.path.read_bytes())
        return None

    def save(self, session):
        payload = json.dumps(session, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if self.windows:
            windows_credentials.save(self.target, payload)
            return
        if self.mac:
            keychain(self.account, "save", payload)
            return
        if os.name != "posix":
            raise ValueError("当前系统不支持保存 MergeHub 浏览器会话。")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as file:
            file.write(payload)
        os.replace(file.name, self.path)

    def clear(self):
        if self.windows:
            windows_credentials.clear(self.target)
        elif self.mac:
            keychain(self.account, "delete")
        else:
            self.path.unlink(missing_ok=True)


def info(session):
    if not session:
        return {"status": "disconnected"}
    status = "connected" if session["expiresAt"] > time.time() else "expired"
    return {"status": status, **{k: session[k] for k in ("apiBaseUrl", "webBaseUrl", "username", "expiresAt")}}


def exchange_failure(exc):
    """Only return known messages. HTTP bodies and exception strings can contain secrets."""
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 401:
            return "authorization_rejected", "授权码已失效或账号不可用（HTTP 401）。请核对账号后重新授权。"
        if exc.code == 403:
            return "access_denied", "服务端拒绝授权（HTTP 403）。请联系管理员检查账号权限。"
        return "exchange_http_error", f"服务端换取会话失败（HTTP {exc.code}）。请检查 MergeHub 服务和 API 地址。"
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, ssl.SSLError):
        return "tls_error", "无法建立安全连接。请检查 MergeHub 的 HTTPS 证书和本机信任设置。"
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "exchange_timeout", "连接 MergeHub 超时。请检查网络后重新授权。"
    if isinstance(exc, (OSError, http.client.HTTPException)):
        return "network_error", "无法连接 MergeHub。请检查本机网络、代理和 API 地址。"
    if isinstance(exc, (ValueError, RecursionError)):
        return "invalid_response", "MergeHub 返回的会话数据无效。请检查 API 地址和服务端版本。"
    return "exchange_failed", "换取 MergeHub 会话时发生异常。请重新连接，若仍失败请联系管理员。"


def storage_failure(exc, store, action="保存"):
    if isinstance(exc, InvalidSession):
        return str(exc)
    if isinstance(exc, windows_credentials.CredentialError):
        return f"{exc}请检查当前用户的 Windows 凭据管理器。"
    if store.windows:
        return f"无法{action}会话。请检查当前用户的 Windows 凭据管理器是否可用。"
    if store.mac:
        return f"无法{action}会话。请检查 macOS 钥匙串是否已解锁并允许插件访问。"
    return f"无法{action}会话。请检查本机插件数据目录的权限和可用空间。"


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
            except Exception as exc:
                login.finish("failed", *exchange_failure(exc))
            if login.result["status"] == "connected":
                message = "连接成功。请关闭此页，返回 Friday。"
            else:
                message = "授权未完成。" + login.result["message"] + " 请返回 Friday 查看连接状态。"
        else:
            self.send_error(400)
            return
        body = ('<!doctype html><meta charset="utf-8"><title>MergeHub</title>'
                '<main style="font:18px/1.6 system-ui;text-align:center;max-width:36em;margin:25vh auto 0;padding:0 1em">'
                '<h2>MergeHub</h2>' + html.escape(message) + '</main>').encode("utf-8")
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
        try:
            server = http.server.HTTPServer(("127.0.0.1", 0), Callback)
        except OSError:
            self.finish("failed", "callback_unavailable", "无法启动本地授权回调。请检查 127.0.0.1 端口监听权限。")
            return self.result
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
            self.finish("failed", "browser_unavailable", "请在运行插件的电脑上设置默认浏览器后重试。")
        return self.result

    def listen(self, server):
        with server:
            while not self.done.is_set() and time.monotonic() < self.deadline:
                server.handle_request()
            if not self.done.is_set():
                self.finish("timeout", "consent_timeout", "等待浏览器授权超过 5 分钟，请重新连接。")

    def finish(self, status, error_code=None, message=None):
        self.result = {"status": status, "apiBaseUrl": self.api}
        if error_code:
            self.result.update(errorCode=error_code, message=message)
        self.done.set()

    def exchange(self, code):
        body = json.dumps({"code": code, "port": self.port, "verifier": self.verifier}).encode()
        request = urllib.request.Request(self.api + "/api/auth/plugin/exchange", body,
                                         {"Content-Type": "application/json"})
        with open_request(request, timeout=15) as response:
            value = json.load(response)
        if not valid_credentials(value) or type(value.get("expiresIn")) is not int or value["expiresIn"] <= 0:
            raise ValueError("Invalid session response.")
        session = {k: value[k] for k in ("tokenName", "tokenValue", "username")}
        session.update(apiBaseUrl=self.api, webBaseUrl=self.web, expiresAt=int(time.time()) + value["expiresIn"])
        try:
            self.store.save(session)
        except Exception as exc:
            # The one-use code already issued a session. Revoke only that new token.
            try:
                revoke = urllib.request.Request(self.api + "/api/auth/logout", method="POST",
                                                headers={session["tokenName"]: session["tokenValue"]})
                with open_request(revoke, timeout=3):
                    pass
            except Exception:
                pass  # Preserve the storage error even if cleanup is unavailable.
            self.finish("failed", "session_save_failed", storage_failure(exc, self.store))
            return
        self.result = info(session)
        self.done.set()
