"""분리 데스크톱 창: 같은 계정의 Windows 자식 세션을 원격 데스크톱 컨트롤(mstscax)로 연다(Windows 전용).

PC에는 자식 세션이 하나만 있으므로, 이미 있으면 사용자에게 확인하고 연결한다. 암호는 Windows 컨트롤이 직접 받는다.
Windows 설정은 바꾸지 않는다(자식 세션이 꺼져 있으면 안내하고 멈춘다).
"""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from datetime import datetime

from .runner import EXIT_OK, EXIT_PROBLEM, EXIT_STOPPED

TITLE = "KakaoTalk Archive 분리 데스크톱 (닫으면 안쪽 백업이 멈출 수 있음 · 최소화하지 않고 두기를 권장)"
NO_SESSION = 0xFFFFFFFF
DESKTOP_SIZE = (1600, 900)  # 분리 데스크톱 해상도. 화면이 작으면 그에 맞춘다

SM_CXSCREEN, SM_CYSCREEN, SM_REMOTESESSION = 0, 1, 0x1000
MB_YESNO, MB_ICONWARNING, MB_DEFBUTTON2, IDYES = 0x4, 0x30, 0x100, 6
WS_OVERLAPPEDWINDOW, WS_VISIBLE = 0x00CF0000, 0x10000000
PM_REMOVE, QS_ALLINPUT = 0x1, 0x04FF


def preflight(enabled: bool, child_id: int, remote: bool) -> tuple[str, str]:
    """연결 전 판정: ("ok" | "ask" | "stop", 사용자에게 보일 문구)."""
    if remote:
        return "stop", "원격 세션(분리 데스크톱 포함) 안에서는 분리 데스크톱을 열 수 없습니다."
    if not enabled:
        return "stop", "이 PC에서 Windows 자식 세션이 꺼져 있습니다. 이 도구는 Windows 설정을 바꾸지 않습니다."
    if child_id != NO_SESSION:
        return "ask", ("이미 열린 분리 데스크톱이 있습니다.\n\nBetterGI 같은 다른 프로그램이 쓰는 중이면 그 화면을 가져와 작업이 방해될 수 있습니다. "
                       "이전에 이 창으로 열었던 것이라면 이어서 연결해도 됩니다.\n\n연결할까요?")
    return "ok", ""


def _child_state() -> tuple[bool, int]:
    """(자식 세션 기능이 켜져 있는지, 지금 있는 자식 세션 번호 또는 NO_SESSION)."""
    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    enabled, child = wintypes.BOOL(), wintypes.ULONG(NO_SESSION)
    if not wts.WTSIsChildSessionsEnabled(ctypes.byref(enabled)):
        raise OSError(f"자식 세션 상태를 읽지 못함 (Windows 오류 {ctypes.get_last_error()})")
    if not wts.WTSGetChildSessionId(ctypes.byref(child)):
        child.value = NO_SESSION
    return bool(enabled.value), child.value


def _log(text: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {text}", flush=True)


class _Events:
    """연결 상태를 로그에 남긴다."""

    def __init__(self, control) -> None:
        self.control = control

    def OnConnected(self, this):
        _log("연결됨")

    def OnLoginComplete(self, this):
        _log("로그인 완료")

    def OnDisconnected(self, this, reason):
        try:
            detail = self.control.GetErrorDescription(reason, self.control.ExtendedDisconnectReason)
        except Exception:  # 설명을 못 읽어도 코드는 남긴다
            detail = ""
        _log(f"연결 끊김 (코드 {reason}) {detail}".rstrip())


def create_window(width: int, height: int, visible: bool = True):
    """원격 데스크톱 컨트롤을 담은 창을 만들고 자식 세션용으로 설정한다(연결은 하지 않는다). (창 핸들, 컨트롤)."""
    import comtypes
    import comtypes.client

    rdp = comtypes.client.GetModule(os.path.join(os.environ["SystemRoot"], "System32", "mstscax.dll"))
    atl, user32 = ctypes.WinDLL("atl"), ctypes.WinDLL("user32", use_last_error=True)
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    if not atl.AtlAxWinInit():
        raise OSError("원격 데스크톱 창을 준비하지 못함(atl.dll)")

    style = WS_OVERLAPPEDWINDOW | (WS_VISIBLE if visible else 0)
    outer = wintypes.RECT(0, 0, width, height)
    user32.AdjustWindowRect(ctypes.byref(outer), WS_OVERLAPPEDWINDOW, False)
    hwnd = user32.CreateWindowExW(0, "AtlAxWin", str(rdp.MsRdpClient9NotSafeForScripting._reg_clsid_), style,
                                  20, 20, outer.right - outer.left, outer.bottom - outer.top, None, None, None, None)
    if not hwnd:
        raise OSError(f"창을 만들지 못함 (Windows 오류 {ctypes.get_last_error()})")
    user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    user32.SetWindowTextW(hwnd, TITLE)

    unknown = ctypes.POINTER(comtypes.IUnknown)()
    atl.AtlAxGetControl.argtypes = [wintypes.HWND, ctypes.POINTER(ctypes.POINTER(comtypes.IUnknown))]
    if atl.AtlAxGetControl(hwnd, ctypes.byref(unknown)) != 0:
        raise OSError("원격 데스크톱 컨트롤을 만들지 못함")
    control = unknown.QueryInterface(rdp.IMsRdpClient9)
    control.Server = "localhost"
    control.DesktopWidth, control.DesktopHeight = width, height
    control.ColorDepth = 32
    control.AdvancedSettings9.SmartSizing = True  # 창 크기를 바꾸면 화면을 늘리고 줄인다
    control.AdvancedSettings9.EnableCredSspSupport = True
    control.QueryInterface(rdp.IMsRdpExtendedSettings).Property["ConnectToChildSession"] = True
    return hwnd, control


def _pump(hwnd) -> None:
    """창이 닫힐 때까지 메시지를 처리한다."""
    user32 = ctypes.WinDLL("user32")
    user32.IsWindow.argtypes = [wintypes.HWND]
    message = wintypes.MSG()
    while user32.IsWindow(hwnd):
        user32.MsgWaitForMultipleObjects(0, None, False, 200, QS_ALLINPUT)
        while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, PM_REMOVE):
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))


def open_desktop() -> int:
    """분리 데스크톱 창을 열고 닫힐 때까지 기다린다."""
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    user32 = ctypes.windll.user32
    try:
        enabled, child = _child_state()
    except OSError as exc:
        _log(f"분리 데스크톱을 열지 못함: {exc}")
        return EXIT_PROBLEM
    action, message = preflight(enabled, child, bool(user32.GetSystemMetrics(SM_REMOTESESSION)))
    if action == "stop":
        _log(message)
        return EXIT_PROBLEM
    if action == "ask" and user32.MessageBoxW(None, message, "분리 데스크톱", MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2) != IDYES:
        _log("연결하지 않았습니다.")
        return EXIT_STOPPED

    import comtypes
    import comtypes.client

    width = min(DESKTOP_SIZE[0], user32.GetSystemMetrics(SM_CXSCREEN) - 40)
    height = min(DESKTOP_SIZE[1], user32.GetSystemMetrics(SM_CYSCREEN) - 120)
    try:
        hwnd, control = create_window(width, height)
        events = comtypes.client.GetEvents(control, _Events(control))
        _log(f"분리 데스크톱에 연결합니다 ({width}x{height}). Windows 암호를 물으면 직접 입력하세요.")
        control.Connect()
        _pump(hwnd)
    except (OSError, comtypes.COMError) as exc:
        _log(f"분리 데스크톱을 열지 못함: {exc}")
        return EXIT_PROBLEM
    del events  # 창이 닫힐 때까지 이벤트 연결을 유지한다
    _log("창을 닫았습니다. 분리 데스크톱의 프로그램은 그대로 남습니다(끝내려면 그 안에서 로그아웃).")
    return EXIT_OK
