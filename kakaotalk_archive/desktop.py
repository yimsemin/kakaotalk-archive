"""분리 데스크톱 창: 같은 계정의 Windows 자식 세션을 원격 데스크톱 컨트롤(mstscax)로 연다(Windows 전용).

PC에는 자식 세션이 하나만 있으므로 이 도구가 만든 것에만 연결하고, 다른 프로그램의 것은 건드리지 않는다.
새로 열면 그 안에서 카카오톡과 대시보드를 켜고, 창을 닫거나 연결을 끊으면 로그아웃해 안의 프로그램을 모두 끝낸다.
암호는 Windows 컨트롤이 직접 받는다. Windows 설정은 바꾸지 않는다(자식 세션이 꺼져 있으면 안내하고 멈춘다).
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
import webbrowser
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

from .dashboard import LOCK_FILE, LOG_DIR, URL_FILE, _in_remote_session, _set_window_title, _try_lock, _windows_session
from .runner import EXIT_OK, EXIT_PROBLEM, EXIT_STOPPED

ROOT = Path(__file__).resolve().parent.parent
TITLE = "KakaoTalk Archive 분리 데스크톱 (닫으면 끝납니다 · 최소화하지 마세요)"
CONSOLE_TITLE = "KakaoTalk Archive 분리 데스크톱 — 이 창을 닫으면 분리 데스크톱도 끝납니다"
DESKTOP_LOCK = "desktop.lock"  # 창을 둘 열면 나중 창이 연결을 가져가므로 하나만 연다
OWNER_FILE = "desktop.session"  # 이 도구가 만든 분리 데스크톱의 세션 번호와 PC를 켠 시각
DESKTOP_LOG = "desktop.log"  # 연결부터 종료까지의 기록
DESKTOP_LOG_LIMIT = 200_000  # 이 크기를 넘으면 새로 쓴다
NO_SESSION = 0xFFFFFFFF
DESKTOP_SIZE = (1600, 900)  # 분리 데스크톱 해상도. 화면이 작으면 그에 맞춘다
READY_WAIT = 5  # 로그인한 뒤 안의 바탕 화면이 준비되기를 기다리는 시간(초)

SM_CXSCREEN, SM_CYSCREEN = 0, 1
MB_YESNO, MB_ICONWARNING, MB_DEFBUTTON2, MB_SETFOREGROUND, IDYES = 0x4, 0x30, 0x100, 0x10000, 6
WM_CLOSE, GWLP_WNDPROC = 0x10, -4
# 연결이 끊긴 확장 이유: 로그오프(2, 12)나 다른 연결이 가져감(5)이면 이 창에서 끝내지 않는다
KEEP_SESSION_REASONS = {2, 5, 12}
WS_OVERLAPPEDWINDOW, WS_VISIBLE = 0x00CF0000, 0x10000000
PM_REMOVE, QS_ALLINPUT = 0x1, 0x04FF


def preflight(enabled: bool, child_id: int, remote: bool, mine: bool) -> tuple[str, str]:
    """연결 전 판정: ("new" | "resume" | "stop", 사용자에게 보일 문구). mine은 지금 있는 자식 세션을 이 도구가 만들었는가."""
    if remote:
        return "stop", "원격 세션(분리 데스크톱 포함) 안에서는 분리 데스크톱을 열 수 없습니다."
    if not enabled:
        return "stop", ("이 PC에서 Windows 자식 세션이 꺼져 있어 분리 데스크톱을 열 수 없습니다. "
                        "켜려면 관리자 권한이 필요하며, 이 도구는 Windows 설정을 바꾸지 않습니다.")
    if child_id == NO_SESSION:
        return "new", ""
    if mine:
        return "resume", ""
    return "stop", ("다른 프로그램(BetterGI 등)이 분리 데스크톱을 열어 두어 새로 열 수 없습니다. PC에서는 한 번에 하나만 열 수 있습니다.\n"
                    "그 프로그램에서 분리 데스크톱을 끝내거나 PC를 다시 시작한 뒤 실행하세요.")


def _child_state() -> tuple[bool, int]:
    """(자식 세션 기능이 켜져 있는지, 지금 있는 자식 세션 번호 또는 NO_SESSION)."""
    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    enabled, child = wintypes.BOOL(), wintypes.ULONG(NO_SESSION)
    if not wts.WTSIsChildSessionsEnabled(ctypes.byref(enabled)):
        raise OSError(f"자식 세션 상태를 읽지 못함 (Windows 오류 {ctypes.get_last_error()})")
    if not wts.WTSGetChildSessionId(ctypes.byref(child)):
        child.value = NO_SESSION
    return bool(enabled.value), child.value


def _child_id() -> int:
    try:
        return _child_state()[1]
    except OSError:
        return NO_SESSION


def _boot_time() -> int:
    tick = ctypes.windll.kernel32.GetTickCount64
    tick.restype = ctypes.c_ulonglong
    return int(time.time() - tick() / 1000)


def _remember(child: int) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    (LOG_DIR / OWNER_FILE).write_text(f"{child} {_boot_time()}", encoding="utf-8")


def _is_mine(child: int) -> bool:
    """PC를 다시 켜면 세션 번호가 다시 쓰이므로 켠 시각까지 같아야 한다."""
    try:
        saved, boot = map(int, (LOG_DIR / OWNER_FILE).read_text(encoding="utf-8").split())
    except (OSError, ValueError):
        return False
    return saved == child and abs(boot - _boot_time()) < 120


def _log(text: str) -> None:
    line = f"{datetime.now():%H:%M:%S} {text}"
    print(line, flush=True)
    try:
        with open(LOG_DIR / DESKTOP_LOG, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def _ask(question: str) -> bool:
    flags = MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_SETFOREGROUND
    return ctypes.windll.user32.MessageBoxW(None, question, "분리 데스크톱", flags) == IDYES


# ---- 기존 화면 정리와 분리 데스크톱 안에서 켜기 ----

def _dashboard_running() -> bool:
    lock = _try_lock(LOG_DIR / LOCK_FILE)
    if lock is None:
        return True
    lock.close()
    return False


def _dashboard_api(path: str, body: dict | None = None) -> tuple[int, dict]:
    """켜져 있는 대시보드에 요청한다. (그 대시보드의 세션 번호, 응답)."""
    url, _, session = (LOG_DIR / URL_FILE).read_text(encoding="utf-8").strip().partition("\n")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=3) as page:
        token = re.search(r'name="token" content="([^"]+)"', page.read().decode("utf-8")).group(1)
    request = urllib.request.Request(url.rstrip("/") + path, data=None if body is None else json.dumps(body).encode(), headers={"X-Token": token})
    with opener.open(request, timeout=3) as response:
        return int(session or -1), json.load(response)


def _close_dashboard() -> str:
    """기존 화면의 대시보드를 끝낸다. 끝내지 못했으면 그 이유를 돌려준다."""
    if not _dashboard_running():
        return ""
    try:
        _dashboard_api("/api/quit", {})
    except urllib.error.HTTPError as exc:
        if exc.code == 409:
            return "기존 화면의 대시보드에서 작업이 진행 중입니다. 끝나거나 멈춘 뒤 다시 실행하세요."
        return "기존 화면의 대시보드를 끝내지 못했습니다. 그 화면에서 [종료]를 누른 뒤 다시 실행하세요."
    except (OSError, ValueError, AttributeError):
        return "기존 화면의 대시보드를 끝내지 못했습니다. 그 화면에서 [종료]를 누른 뒤 다시 실행하세요."
    deadline = time.time() + 10
    while _dashboard_running():
        if time.time() > deadline:
            return "기존 화면의 대시보드가 아직 켜져 있습니다. 검은 창을 닫고 다시 실행하세요."
        time.sleep(0.2)
    return ""


def _running_job(child: int) -> str:
    """분리 데스크톱의 대시보드에서 진행 중인 작업 이름. 없거나 알 수 없으면 빈 문자열."""
    if not _dashboard_running():
        return ""
    try:
        session, state = _dashboard_api("/api/state")
    except (OSError, ValueError, AttributeError):
        return ""
    job = state.get("job")
    return job["title"] if session == child and job and job["state"] != "done" else ""


def _kakaotalk_path() -> Path | None:
    for name in ("ProgramFiles", "ProgramFiles(x86)"):
        path = Path(os.environ.get(name, "")) / "Kakao" / "KakaoTalk" / "KakaoTalk.exe"
        if path.is_file():
            return path
    return None


def _kakaotalk_running() -> bool:
    result = subprocess.run(["tasklist", "/FI", "IMAGENAME eq KakaoTalk.exe", "/FI", f"SESSION eq {_windows_session()}", "/NH"],
                            capture_output=True, check=False)
    return b"KakaoTalk.exe" in result.stdout


def _close_kakaotalk() -> None:
    subprocess.run(["taskkill", "/F", "/IM", "KakaoTalk.exe", "/FI", f"SESSION eq {_windows_session()}"], capture_output=True, check=False)


def start_kakaotalk() -> None:
    path = _kakaotalk_path()
    if path:
        subprocess.Popen([str(path)], cwd=path.parent)
    else:
        print("카카오톡을 찾지 못했습니다. 직접 켜 주세요.", flush=True)


def browser_opener(use_edge: bool):
    """고른 브라우저로 주소를 여는 함수. Edge가 없으면 기본 브라우저로 연다."""
    if use_edge:
        for name in ("ProgramFiles(x86)", "ProgramFiles"):
            edge = Path(os.environ.get(name, "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if edge.is_file():
                return lambda url: subprocess.Popen([str(edge), url])
    return webbrowser.open


def _start_inside(session: int, use_edge: bool) -> None:
    """분리 데스크톱에서 KakaoTalk-Archive.cmd를 실행한다. 그 안에서 카카오톡과 대시보드가 켜진다.

    다른 세션에서 프로그램을 켜려고 작업 스케줄러에 작업을 잠깐 만들었다가 바로 지운다(관리자 권한 불필요).
    """
    import comtypes.client

    service = comtypes.client.CreateObject("Schedule.Service", dynamic=True)
    service.Connect()
    folder = service.GetFolder("\\")
    definition = service.NewTask(0)
    definition.Settings.DisallowStartIfOnBatteries = False
    definition.Settings.StopIfGoingOnBatteries = False
    definition.Settings.ExecutionTimeLimit = "PT0S"
    definition.Settings.Priority = 5  # 기본값(7)은 낮은 우선순위로 켜진다
    action = definition.Actions.Create(0)
    action.Path = "cmd.exe"
    action.Arguments = f'/c ""{ROOT / "KakaoTalk-Archive.cmd"}" inside{" edge" if use_edge else ""}"'
    action.WorkingDirectory = str(ROOT)
    name = f"KakaoTalkArchive-desktop-{os.getpid()}"
    task = folder.RegisterTaskDefinition(name, definition, 6, None, None, 3)  # 만들거나 덮어쓰기, 로그인한 사용자로
    try:
        task.RunEx(None, 4, session, "")  # 4: 지정한 세션에서 실행
        time.sleep(1)
    finally:
        folder.DeleteTask(name, 0)


def _logoff(child: int, wait: bool = True) -> bool:
    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    wts.WTSLogoffSession.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL]
    return bool(wts.WTSLogoffSession(None, child, wait))


def _end(child: int) -> None:
    _log("분리 데스크톱을 끝내는 중입니다.")
    if _logoff(child):
        (LOG_DIR / OWNER_FILE).unlink(missing_ok=True)
        _log("분리 데스크톱을 끝냈습니다.")
    else:
        _log(f"분리 데스크톱을 끝내지 못했습니다(Windows 오류 {ctypes.get_last_error()}). 다시 실행해 연결한 뒤 안에서 Win+R을 누르고 logoff를 입력하세요.")


def _end_question(job: str, disconnected: bool) -> str:
    text = "분리 데스크톱을 끝낼까요?\n카카오톡과 대시보드가 모두 종료됩니다."
    if job:
        text += f"\n\n지금 '{job}' 작업이 진행 중이라 중단됩니다. 저장까지 마치려면 [아니요]를 누르고 안의 대시보드에서 [멈추기]를 누르세요."
    if disconnected:
        text += "\n\n[아니요]를 누르면 켜 둡니다. 실행 파일을 다시 열면 이어서 연결합니다."
    return text


# ---- 창과 연결 ----

class _Events:
    """연결 상태를 로그에 남기고, 연결이 끊기면 창을 닫는다."""

    def __init__(self, control, hwnd) -> None:
        self.control, self.hwnd = control, hwnd
        self.logged_in, self.disconnected, self.reason = False, False, 0

    def OnConnected(self, this):
        _log("연결됨")

    def OnLoginComplete(self, this):
        self.logged_in = True
        _log("로그인 완료")

    def OnDisconnected(self, this, reason):
        try:
            self.reason = int(self.control.ExtendedDisconnectReason)
            detail = self.control.GetErrorDescription(reason, self.reason)
        except Exception:  # 설명을 못 읽어도 코드는 남긴다
            detail = ""
        self.disconnected = True
        _log(f"연결 끊김 (코드 {reason}, {self.reason}) {detail}".rstrip())
        # 끊긴 빈 창을 남기지 않는다. 컨트롤의 이벤트 안에서 바로 없애지 않고 닫기 요청만 보낸다.
        user32 = ctypes.WinDLL("user32")
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)


def _confirm_close(hwnd, may_close):
    """사용자가 창을 닫으려 하면 may_close()가 참일 때만 닫는다. 돌려준 콜백은 창이 있는 동안 붙들고 있어야 한다."""
    user32 = ctypes.WinDLL("user32")
    proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.CallWindowProcW.restype = ctypes.c_ssize_t
    original = []

    def proc(window, message, wparam, lparam):
        if message == WM_CLOSE and not may_close():
            return 0
        return user32.CallWindowProcW(original[0], window, message, wparam, lparam)

    callback = proc_type(proc)
    original.append(user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(callback, ctypes.c_void_p)))
    return callback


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


def _pump(hwnd, tick=lambda: None) -> None:
    """창이 닫힐 때까지 메시지를 처리한다."""
    user32 = ctypes.WinDLL("user32")
    user32.IsWindow.argtypes = [wintypes.HWND]
    message = wintypes.MSG()
    while user32.IsWindow(hwnd):
        user32.MsgWaitForMultipleObjects(0, None, False, 200, QS_ALLINPUT)
        while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, PM_REMOVE):
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))
        tick()


class _Session:
    """창 하나가 떠 있는 동안의 상태: 이 도구의 자식 세션, 안에서 켰는지, 끝내기로 했는지."""

    def __init__(self, events, control, resume: int, use_edge: bool = False) -> None:
        self.events, self.control, self.use_edge = events, control, use_edge
        self.child = resume  # 이 도구의 자식 세션(아직 없으면 NO_SESSION)
        self.started = resume != NO_SESSION  # 이어서 연결할 때는 안의 프로그램을 다시 켜지 않는다
        self.ready_since: float | None = None
        self.ending = False

    def tick(self) -> None:
        if self.started or self.events.disconnected:
            return
        if not (self.events.logged_in or self.control.Connected == 1):
            return
        child = _child_id()
        if child == NO_SESSION:
            return
        if self.ready_since is None:
            self.child, self.ready_since = child, time.time()
            _remember(child)  # 지금부터 이 도구의 세션이다(검은 창을 닫아도 끝낼 수 있게)
        elif time.time() - self.ready_since >= READY_WAIT:
            self.started = True
            try:
                _start_inside(child, self.use_edge)
                _log("분리 데스크톱에서 카카오톡과 대시보드를 켭니다.")
            except Exception as exc:  # 켜지 못해도 연결은 유지하고 직접 할 일을 알린다
                _log(f"자동으로 켜지 못했습니다({exc}). 분리 데스크톱에서 KakaoTalk-Archive.cmd를 실행하세요: {ROOT}")

    def may_close(self) -> bool:
        if self.events.disconnected or self.child == NO_SESSION:
            return True
        _log("창 닫기를 눌렀습니다. 끝낼지 묻습니다.")
        self.ending = _ask(_end_question(_running_job(self.child), disconnected=False))
        _log("[예]를 선택했습니다." if self.ending else "[아니요]를 선택해 창을 그대로 둡니다.")
        return self.ending or self.events.disconnected

    def finish(self) -> None:
        """창이 닫힌 뒤 분리 데스크톱을 끝낸다. 백업 작업 중에 연결이 끊긴 경우만 묻는다. 어느 경로든 마지막 상태를 기록한다."""
        if self.child == NO_SESSION:
            return
        if _child_id() != self.child:
            _log("분리 데스크톱이 끝났습니다.")
        elif self.events.reason in KEEP_SESSION_REASONS:
            _log("다른 곳에서 연결을 가져갔거나 로그오프 중이라 그대로 둡니다.")
        elif self.ending:
            _end(self.child)
        else:
            _log(("연결이 끊겨 " if self.events.disconnected else "") + "창이 닫혔습니다.")
            job = _running_job(self.child)
            if not job or _ask(_end_question(job, disconnected=True)):
                _end(self.child)
            else:
                _log("[아니요]를 선택해 분리 데스크톱은 켜져 있습니다. KakaoTalk-Archive-Desktop.cmd를 다시 실행하면 이어서 연결합니다.")


def _on_console_close(session: _Session):
    """검은 창을 닫으면 분리 데스크톱도 끝낸다."""
    handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

    def handle(event):
        if event in (2, 5, 6) and session.child != NO_SESSION:  # 창 닫기, 로그오프, 종료
            _log("검은 창이 닫혀 분리 데스크톱을 끝냅니다.")
            _logoff(session.child, wait=False)
        return False

    callback = handler_type(handle)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(callback, True)
    return callback


def _key(choices: str) -> str:
    """choices 가운데 하나를 누를 때까지 기다린다(Enter 없이 바로). Enter는 "enter", Ctrl+C와 Esc는 "n"."""
    import msvcrt

    hangul = {"ㅠ": "b", "ㅜ": "n"}  # 한글 입력 상태에서 누른 B·N
    while True:
        pressed = msvcrt.getwch()
        if pressed in ("\x00", "\xe0"):  # 방향키·기능키는 두 글자로 온다
            msvcrt.getwch()
            continue
        key = {"\r": "enter", "\x03": "n", "\x1b": "n"}.get(pressed) or hangul.get(pressed, pressed.lower())
        if key == "enter" or key in choices:
            return key


def _confirm_start(resume: bool) -> str:
    """무엇이 켜지는지 알리고 고르게 한다. "enter"(열기) / "b"(Edge로 열기) / "n"(취소)."""
    if resume:
        print("켜 둔 분리 데스크톱에 다시 연결합니다.\n\n[Enter] 연결   [N] 취소", flush=True)
        return _key("n")
    print("\n분리 데스크톱을 열고 그 안에서 다음을 켭니다.\n\n"
          "  1. 카카오톡 (기존 화면의 카카오톡이 로그아웃될 수 있습니다.)\n"
          "  2. KakaoTalk-Archive.cmd\n"
          "  3. 대시보드 웹페이지 (기본 브라우저)\n\n"
          "분리 데스크톱 창을 닫거나, 연결 끊기를 하여 종료할 수 있습니다.\n\n"
          "[Enter] 바로 열기   [B] Edge 브라우저로 열기   [N] 취소", flush=True)
    return _key("bn")


def open_desktop() -> int:
    """분리 데스크톱 창을 열고 닫힐 때까지 기다린다."""
    lock = _try_lock(LOG_DIR / DESKTOP_LOCK)
    if lock is None:
        print("분리 데스크톱 창이 이미 열려 있습니다. 작업 표시줄에서 확인하세요.", flush=True)
        return EXIT_STOPPED
    with lock:
        log = LOG_DIR / DESKTOP_LOG
        if log.exists() and log.stat().st_size > DESKTOP_LOG_LIMIT:
            log.unlink()
        _log(f"---- {datetime.now():%Y-%m-%d} 분리 데스크톱 실행")
        return _open()


def _open() -> int:
    _set_window_title(CONSOLE_TITLE)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    user32 = ctypes.windll.user32
    try:
        enabled, child = _child_state()
    except OSError as exc:
        _log(f"분리 데스크톱을 열지 못함: {exc}")
        return EXIT_PROBLEM
    action, message = preflight(enabled, child, _in_remote_session(), _is_mine(child))
    if action == "stop":
        _log(message)
        return EXIT_PROBLEM
    resume = action == "resume"
    choice = _confirm_start(resume)
    if choice == "n":
        _log("열지 않았습니다.")
        return EXIT_STOPPED
    if not resume:
        if problem := _close_dashboard():
            _log(problem)
            return EXIT_PROBLEM
        _close_kakaotalk()

    import comtypes
    import comtypes.client

    width = min(DESKTOP_SIZE[0], user32.GetSystemMetrics(SM_CXSCREEN) - 40)
    height = min(DESKTOP_SIZE[1], user32.GetSystemMetrics(SM_CYSCREEN) - 120)
    try:
        hwnd, control = create_window(width, height)
        events = _Events(control, hwnd)
        connection = comtypes.client.GetEvents(control, events)
        session = _Session(events, control, child if resume else NO_SESSION, choice == "b")
        callbacks = _confirm_close(hwnd, session.may_close), _on_console_close(session)
        _log("분리 데스크톱에 연결합니다. Windows 암호를 물으면 직접 입력하세요.")
        control.Connect()
        _pump(hwnd, session.tick)
        session.finish()
    except (OSError, comtypes.COMError) as exc:
        _log(f"분리 데스크톱을 열지 못함: {exc}")
        return EXIT_PROBLEM
    del connection, callbacks  # 창이 닫힐 때까지 이벤트 연결과 콜백을 유지한다
    if session.child == NO_SESSION:
        _log("분리 데스크톱에 로그인하지 못한 채 창이 닫혔습니다.")
        return EXIT_PROBLEM
    return EXIT_OK
