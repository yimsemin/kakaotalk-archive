"""분리 데스크톱에 로그인할 Windows 암호의 저장(Windows 전용). 사용자가 저장을 고른 경우에만 쓴다.

Windows 자격 증명 관리자(현재 사용자, 이 PC)에 두며 프로젝트 폴더·설정·로그에는 쓰지 않는다.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

TARGET = "kakaotalk-archive/desktop"
CRED_TYPE_GENERIC, CRED_PERSIST_LOCAL_MACHINE = 1, 2
ERROR_NOT_FOUND, ERROR_CANCELLED = 1168, 1223
NAME_SAM_COMPATIBLE = 2
MAX_USER, MAX_PASSWORD = 513, 257
CREDUI_DO_NOT_PERSIST, CREDUI_ALWAYS_SHOW_UI, CREDUI_GENERIC_CREDENTIALS = 0x2, 0x80, 0x40000


class _Credential(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.c_void_p),
                ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]


class _UiInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hwndParent", wintypes.HWND), ("pszMessageText", wintypes.LPCWSTR),
                ("pszCaptionText", wintypes.LPCWSTR), ("hbmBanner", wintypes.HBITMAP)]


def _advapi():
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(_Credential))]
    advapi.CredWriteW.argtypes = [ctypes.POINTER(_Credential), wintypes.DWORD]
    advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi.CredFree.argtypes = [ctypes.c_void_p]
    return advapi


def load(target: str = TARGET) -> tuple[str, str] | None:
    """저장한 (사용자 이름, 암호). 없거나 읽지 못하면 None."""
    advapi, found = _advapi(), ctypes.POINTER(_Credential)()
    if not advapi.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(found)):
        return None
    try:
        item = found.contents
        blob = ctypes.string_at(item.CredentialBlob, item.CredentialBlobSize) if item.CredentialBlobSize else b""
        return item.UserName or "", blob.decode("utf-16-le")
    finally:
        advapi.CredFree(found)


def save(user: str, password: str, target: str = TARGET) -> None:
    blob = password.encode("utf-16-le")
    buffer = ctypes.create_string_buffer(blob, len(blob))
    item = _Credential(Type=CRED_TYPE_GENERIC, TargetName=target, UserName=user, Persist=CRED_PERSIST_LOCAL_MACHINE,
                       CredentialBlobSize=len(blob), CredentialBlob=ctypes.cast(buffer, ctypes.c_void_p))
    try:
        if not _advapi().CredWriteW(ctypes.byref(item), 0):
            raise OSError(f"암호를 저장하지 못함 (Windows 오류 {ctypes.get_last_error()})")
    finally:
        ctypes.memset(buffer, 0, len(blob))


def delete(target: str = TARGET) -> None:
    """저장한 것을 지운다. 없으면 아무것도 하지 않는다."""
    if not _advapi().CredDeleteW(target, CRED_TYPE_GENERIC, 0) and ctypes.get_last_error() != ERROR_NOT_FOUND:
        raise OSError(f"저장한 암호를 지우지 못함 (Windows 오류 {ctypes.get_last_error()})")


def _current_user() -> str:
    name, size = ctypes.create_unicode_buffer(MAX_USER), wintypes.ULONG(MAX_USER)
    return name.value if ctypes.WinDLL("secur32").GetUserNameExW(NAME_SAM_COMPATIBLE, name, ctypes.byref(size)) else ""


def prompt() -> tuple[str, str] | None:
    """Windows의 입력 창으로 사용자 이름과 암호를 받는다. 취소하거나 암호가 비면 None."""
    info = _UiInfo(cbSize=ctypes.sizeof(_UiInfo), pszCaptionText="분리 데스크톱 암호 저장",
                   pszMessageText="Windows 계정의 암호를 입력하세요(PIN이 아닙니다).")
    user = ctypes.create_unicode_buffer(_current_user(), MAX_USER)
    password = ctypes.create_unicode_buffer(MAX_PASSWORD)
    try:
        result = ctypes.WinDLL("credui").CredUIPromptForCredentialsW(
            ctypes.byref(info), TARGET, None, 0, user, MAX_USER, password, MAX_PASSWORD, None,
            CREDUI_DO_NOT_PERSIST | CREDUI_ALWAYS_SHOW_UI | CREDUI_GENERIC_CREDENTIALS)
        if result == ERROR_CANCELLED or not password.value:
            return None
        if result:
            raise OSError(f"암호 입력 창을 열지 못함 (Windows 오류 {result})")
        return user.value, password.value
    finally:
        ctypes.memset(password, 0, ctypes.sizeof(password))
