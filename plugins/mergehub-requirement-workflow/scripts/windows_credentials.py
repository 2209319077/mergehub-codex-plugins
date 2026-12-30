"""Store the plugin's binary session in Windows Credential Manager for this user."""
import ctypes
from functools import lru_cache
from typing import Optional


class CredentialError(RuntimeError):
    """Only fixed, display-safe messages and numeric Windows errors."""


_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168
_MAX_BLOB_SIZE = 2560
_DWORD = ctypes.c_uint32


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", _DWORD),
        ("Type", _DWORD),
        ("TargetName", ctypes.c_wchar_p),
        ("Comment", ctypes.c_wchar_p),
        ("LastWritten", _DWORD * 2),  # FILETIME
        ("CredentialBlobSize", _DWORD),
        ("CredentialBlob", ctypes.c_void_p),
        ("Persist", _DWORD),
        ("AttributeCount", _DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", ctypes.c_wchar_p),
        ("UserName", ctypes.c_wchar_p),
    ]


@lru_cache(maxsize=1)
def _api():
    # Resolve Windows symbols lazily so other platforms can import this module.
    api = ctypes.WinDLL("advapi32.dll", use_last_error=True)
    pointer = ctypes.POINTER(_CREDENTIALW)
    api.CredReadW.argtypes = [ctypes.c_wchar_p, _DWORD, _DWORD, ctypes.POINTER(pointer)]
    api.CredWriteW.argtypes = [pointer, _DWORD]
    api.CredDeleteW.argtypes = [ctypes.c_wchar_p, _DWORD, _DWORD]
    api.CredReadW.restype = api.CredWriteW.restype = api.CredDeleteW.restype = ctypes.c_int32
    api.CredFree.argtypes = [ctypes.c_void_p]
    api.CredFree.restype = None
    return api


def _validate_target(target):
    if not isinstance(target, str) or not target or "\0" in target:
        raise CredentialError("Windows 会话凭据名称无效。")


def _call(action, name, *args, allow_missing=False):
    try:
        if getattr(_api(), name)(*args):
            return True
        code = ctypes.get_last_error()
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError):
        raise CredentialError(f"无法{action} Windows 会话凭据。") from None
    if allow_missing and code == _ERROR_NOT_FOUND:
        return False
    raise CredentialError(f"{action} Windows 会话凭据失败（错误码 {code}）。")


def read(target: str) -> Optional[bytes]:
    _validate_target(target)
    result = ctypes.POINTER(_CREDENTIALW)()
    if not _call("读取", "CredReadW", target, _CRED_TYPE_GENERIC, 0,
                 ctypes.byref(result), allow_missing=True):
        return None
    if not result:
        raise CredentialError("读取 Windows 会话凭据失败。")
    try:
        size = result.contents.CredentialBlobSize
        data = result.contents.CredentialBlob
        if size > _MAX_BLOB_SIZE or (size and not data):
            raise CredentialError("Windows 会话凭据数据无效。")
        return ctypes.string_at(data, size) if size else b""
    finally:
        _api().CredFree(result)


def save(target: str, payload: bytes) -> None:
    _validate_target(target)
    if not isinstance(payload, bytes):
        raise CredentialError("Windows 会话凭据数据无效。")
    if len(payload) > _MAX_BLOB_SIZE:
        raise CredentialError("Windows 会话凭据超过 2560 字节的容量上限。")
    credential = _CREDENTIALW()
    credential.Type = _CRED_TYPE_GENERIC
    credential.TargetName = target
    credential.UserName = "MergeHub"
    credential.Persist = _CRED_PERSIST_LOCAL_MACHINE
    # CredWriteW takes a byte count, including any embedded NULs.
    buffer = ctypes.create_string_buffer(payload, len(payload))
    credential.CredentialBlobSize = len(payload)
    credential.CredentialBlob = ctypes.addressof(buffer)
    try:
        _call("保存", "CredWriteW", ctypes.byref(credential), 0)
    finally:
        ctypes.memset(buffer, 0, len(payload))


def clear(target: str) -> None:
    _validate_target(target)
    _call("删除", "CredDeleteW", target, _CRED_TYPE_GENERIC, 0, allow_missing=True)
