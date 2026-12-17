"""Per-user API keys in Windows Credential Manager. No file-based fallback."""

import ctypes
import sys
from ctypes import wintypes as win
from functools import cache

SUPPORTED = sys.platform == "win32"
_PREFIX = "LinkedInProfileExtractor/API/"
_GENERIC = 1
_LOCAL_MACHINE = 2
_NOT_FOUND = 1168


class _Credential(ctypes.Structure):
    """CREDENTIALW from wincred.h."""

    _fields_ = [
        ("Flags", win.DWORD),
        ("Type", win.DWORD),
        ("TargetName", win.LPWSTR),
        ("Comment", win.LPWSTR),
        ("LastWritten", win.FILETIME),
        ("CredentialBlobSize", win.DWORD),
        ("CredentialBlob", ctypes.c_void_p),
        ("Persist", win.DWORD),
        ("AttributeCount", win.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", win.LPWSTR),
        ("UserName", win.LPWSTR),
    ]


@cache
def _api():
    if not SUPPORTED:
        raise OSError("Windows Credential Manager is unavailable")
    api = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
    ptr = ctypes.POINTER(_Credential)
    api.CredReadW.argtypes = [win.LPCWSTR, win.DWORD, win.DWORD, ctypes.POINTER(ptr)]
    api.CredWriteW.argtypes = [ptr, win.DWORD]
    api.CredDeleteW.argtypes = [win.LPCWSTR, win.DWORD, win.DWORD]
    api.CredFree.argtypes = [ctypes.c_void_p]
    api.CredFree.restype = None
    return api


def read(provider: str) -> str | None:
    api = _api()
    ptr = ctypes.POINTER(_Credential)()
    if not api.CredReadW(_PREFIX + provider, _GENERIC, 0, ctypes.byref(ptr)):
        if ctypes.get_last_error() == _NOT_FOUND:
            return None
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        data = ctypes.string_at(ptr.contents.CredentialBlob, ptr.contents.CredentialBlobSize)
        return data.decode("utf-16-le")
    except UnicodeDecodeError:
        raise OSError("Invalid stored credential") from None
    finally:
        api.CredFree(ptr)


def save(provider: str, key: str) -> None:
    api = _api()
    blob = ctypes.create_string_buffer(key.encode("utf-16-le"))
    credential = _Credential(
        Type=_GENERIC,
        TargetName=_PREFIX + provider,
        UserName=provider,
        CredentialBlob=ctypes.addressof(blob),
        CredentialBlobSize=ctypes.sizeof(blob) - 1,
        Persist=_LOCAL_MACHINE,
    )
    try:
        if not api.CredWriteW(ctypes.byref(credential), 0):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        ctypes.memset(blob, 0, ctypes.sizeof(blob))


def remove(provider: str) -> bool:
    api = _api()
    if api.CredDeleteW(_PREFIX + provider, _GENERIC, 0):
        return True
    if ctypes.get_last_error() == _NOT_FOUND:
        return False
    raise ctypes.WinError(ctypes.get_last_error())
