from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
from dataclasses import dataclass
from typing import Protocol


class SecretStore(Protocol):
    def set_json(self, target: str, value: dict) -> None: ...
    def get_json(self, target: str) -> dict | None: ...
    def delete(self, target: str) -> None: ...


class InMemorySecretStore:
    """Test-only store. Production Windows code uses Credential Manager."""

    def __init__(self):
        self.values: dict[str, dict] = {}

    def set_json(self, target: str, value: dict) -> None:
        self.values[target] = json.loads(json.dumps(value))

    def get_json(self, target: str) -> dict | None:
        value = self.values.get(target)
        return json.loads(json.dumps(value)) if value is not None else None

    def delete(self, target: str) -> None:
        self.values.pop(target, None)


if os.name == "nt":
    _LPWSTR = ctypes.c_wchar_p

    class _Credential(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", _LPWSTR),
            ("Comment", _LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", _LPWSTR),
            ("UserName", _LPWSTR),
        ]


class WindowsCredentialStore:
    """Current-user Windows Credential Manager JSON store.

    Only opaque UTF-8 blobs are stored. Callers never receive a filesystem path
    and no credential value is included in domain records or logs.
    """

    _CRED_TYPE_GENERIC = 1
    _CRED_PERSIST_LOCAL_MACHINE = 2

    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("Windows Credential Manager is required for live OAuth")
        self._advapi = ctypes.WinDLL("Advapi32.dll")
        self._advapi.CredWriteW.argtypes = [ctypes.POINTER(_Credential), wintypes.DWORD]
        self._advapi.CredWriteW.restype = wintypes.BOOL
        self._advapi.CredReadW.argtypes = [
            _LPWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(_Credential)),
        ]
        self._advapi.CredReadW.restype = wintypes.BOOL
        self._advapi.CredDeleteW.argtypes = [_LPWSTR, wintypes.DWORD, wintypes.DWORD]
        self._advapi.CredDeleteW.restype = wintypes.BOOL
        self._advapi.CredFree.argtypes = [ctypes.c_void_p]
        self._advapi.CredFree.restype = wintypes.BOOL

    @staticmethod
    def _validate_target(target: str) -> str:
        if not target or len(target) > 256 or any(char in target for char in "\r\n"):
            raise ValueError("invalid secure credential target")
        return target

    def set_json(self, target: str, value: dict) -> None:
        target = self._validate_target(target)
        payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        blob = (ctypes.c_ubyte * len(payload)).from_buffer_copy(payload)
        credential = _Credential(
            Flags=0,
            Type=self._CRED_TYPE_GENERIC,
            TargetName=target,
            Comment=None,
            LastWritten=ctypes.wintypes.FILETIME(),
            CredentialBlobSize=len(payload),
            CredentialBlob=ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte)),
            Persist=self._CRED_PERSIST_LOCAL_MACHINE,
            AttributeCount=0,
            Attributes=None,
            TargetAlias=None,
            UserName=None,
        )
        if not self._advapi.CredWriteW(ctypes.byref(credential), 0):
            raise OSError(ctypes.get_last_error(), "Windows Credential Manager write failed")

    def get_json(self, target: str) -> dict | None:
        target = self._validate_target(target)
        pointer = ctypes.POINTER(_Credential)()
        if not self._advapi.CredReadW(target, self._CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
            return None
        try:
            credential = pointer.contents
            raw = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
            value = json.loads(raw.decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("secure credential payload must be an object")
            return value
        finally:
            self._advapi.CredFree(pointer)

    def delete(self, target: str) -> None:
        target = self._validate_target(target)
        self._advapi.CredDeleteW(target, self._CRED_TYPE_GENERIC, 0)
