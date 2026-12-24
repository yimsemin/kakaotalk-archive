"""분리 데스크톱 창: 같은 계정의 Windows 자식 세션을 원격 데스크톱 컨트롤(mstscax)로 연다(Windows 전용).

PC에는 자식 세션이 하나만 있으므로 이 도구가 만든 것에만 연결하고, 다른 프로그램의 것은 건드리지 않는다.
새로 열면 그 안에서 카카오톡과 대시보드를 켜고, 창을 닫거나 연결을 끊으면 로그아웃해 안의 프로그램을 모두 끝낸다.
암호는 Windows 컨트롤이 직접 받거나, 사용자가 저장해 둔 것(credential)을 컨트롤에 넘긴다. Windows 설정은 바꾸지 않는다(자식 세션이 꺼져 있으면 안내하고 멈춘다).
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

from . import credential
from .clock import now_iso
from .control import LOGIN_CODE, PROGRESS_FILE
from .dashboard import ICON, LOCK_FILE, LOG_DIR, URL_FILE, _in_remote_session, _set_window_title, _try_lock, _windows_session
from .jsonio import read_json, write_json
from .runner import EXIT_OK, EXIT_PROBLEM, EXIT_STOPPED

ROOT = Path(__file__).resolve().parent.parent
TITLE = "KakaoTalk Archive 분리 데스크톱 (닫으면 끝납니다 · 최소화하지 마세요)"
CONSOLE_TITLE = "KakaoTalk Archive 분리 데스크톱 — 이 창을 닫으면 분리 데스크톱도 끝납니다"
JOB_TITLE = "카카오톡 백업 진행 중 - 닫지 마세요"  # desktop --run의 검은 창. 작업이 끝나면 JOB_DONE_TITLE로 바뀐다
JOB_DONE_TITLE = "카카오톡 백업 끝 - 닫아도 됩니다"
DESKTOP_LOCK = "desktop.lock"  # 창을 둘 열면 나중 창이 연결을 가져가므로 하나만 연다
OWNER_FILE = "desktop.session"  # 이 도구가 만든 분리 데스크톱의 세션 번호와 PC를 켠 시각
DESKTOP_LOG = "desktop.log"  # 연결부터 종료까지의 기록
DESKTOP_LOG_LIMIT = 200_000  # 이 크기를 넘으면 새로 쓴다
NO_SESSION = 0xFFFFFFFF
DESKTOP_SIZE = (1600, 900)  # 분리 데스크톱 해상도. 화면이 작으면 그에 맞춘다
JOB_FILE = "desktop_job.json"  # 에이전트가 `desktop --run`의 진행을 읽는 기록(백업 폴더 안)
JOB_START_WAIT = 300  # 안에서 run이 시작했다는 기록을 기다리는 시간(초)
INSIDE_KAKAOTALK_WAIT = 90  # 안에서 카카오톡 프로세스가 뜨기를 기다리는 시간(초)
INSIDE_KAKAOTALK_GRACE = 20  # 프로세스가 뜬 뒤 로그인·목록이 준비되기를 기다리는 시간(초)
READY_WAIT = 5  # 로그인한 뒤 안의 바탕 화면이 준비되기를 기다리는 시간(초)

# 자식 세션을 켜는 명령(관리자 PowerShell에 붙여 넣는다). 끌 때는 $true를 $false로 바꾼다. 이 도구는 실행하지 않고 보여 주기만 한다
ENABLE_COMMAND = ("Add-Type -Namespace Native -Name Wts -MemberDefinition '[DllImport(\"wtsapi32.dll\")] public static extern bool WTSEnableChildSessions(bool enable);'; "
                  "[Native.Wts]::WTSEnableChildSessions($true)")

SM_CXSCREEN, SM_CYSCREEN, SM_CXICON, SM_CXSMICON = 0, 1, 11, 49
WM_SETICON, ICON_SMALL, ICON_BIG, IMAGE_ICON, LR_LOADFROMFILE = 0x80, 0, 1, 1, 0x10
MB_YESNO, MB_ICONWARNING, MB_DEFBUTTON2, MB_SETFOREGROUND, IDYES = 0x4, 0x30, 0x100, 0x10000, 6
WM_CLOSE, GWLP_WNDPROC = 0x10, -4
# 연결이 끊긴 확장 이유: 로그오프(2, 12)나 다른 연결이 가져감(5)이면 이 창에서 끝내지 않는다
KEEP_SESSION_REASONS = {2, 5, 12}
# 암호가 틀렸다는 신호: 연결 끊김 코드와 로그온 오류. 저장한 암호는 바로 지워 계정 잠금을 막는다
BAD_PASSWORD_DISCONNECTS = {0x807, 0xA07}
BAD_PASSWORD_LOGONS = {0, -1073741715}  # 뒤의 값은 STATUS_LOGON_FAILURE(0xC000006D)
LOCKED_ACCOUNT_DISCONNECT = 0xD07  # 로그인 실패가 많아 Windows 계정이 잠김
WS_OVERLAPPEDWINDOW, WS_VISIBLE = 0x00CF0000, 0x10000000
PM_REMOVE, QS_ALLINPUT = 0x1, 0x04FF


def preflight(enabled: bool, child_id: int, remote: bool, mine: bool) -> tuple[str, str]:
    """연결 전 판정: ("new" | "resume" | "stop", 사용자에게 보일 문구). mine은 지금 있는 자식 세션을 이 도구가 만들었는가."""
    if remote:
        return "stop", "원격 세션(분리 데스크톱 포함) 안에서는 분리 데스크톱을 열 수 없습니다."
    if not enabled:
        return "stop", ("이 PC에서 Windows 자식 세션이 꺼져 있어 분리 데스크톱을 열 수 없습니다. "
                        "이 도구는 Windows 설정을 바꾸지 않습니다. 켜려면 [시작]에서 PowerShell을 찾아 '관리자 권한으로 실행'한 뒤 "
                        "아래 한 줄을 붙여 넣고, True가 나오면 이 도구를 다시 실행하세요.\n\n" + ENABLE_COMMAND)
    if child_id == NO_SESSION:
        return "new", ""
    if mine:
        return "resume", ""
    return "stop", ("다른 프로그램(BetterGI 등)이 분리 데스크톱을 열어 두어 새로 열 수 없습니다. PC에서는 한 번에 하나만 열 수 있습니다.\n"
                    "그 프로그램에서 분리 데스크톱을 끝내거나 PC를 다시 시작한 뒤 실행하세요.")


def login_failure(code: int) -> str:
    """로그인하지 못한 채 끝났을 때 보일 문구. code는 연결 끊김 코드(끊기지 않고 창이 닫혔으면 0)."""
    if code == LOCKED_ACCOUNT_DISCONNECT:
        return "로그인 실패가 많아 Windows 계정이 잠시 잠겼습니다. 10분쯤 기다렸다가 다시 실행하세요. 기다리는 동안에는 암호를 입력하지 마세요."
    if code in BAD_PASSWORD_DISCONNECTS:
        return "Windows 암호가 맞지 않아 로그인하지 못했습니다. PIN이 아닌 계정 암호를 입력하세요."
    return "분리 데스크톱에 로그인하지 않은 채 창이 닫혔습니다."


SAFE_ARG = re.compile(r"^[\w.:=/-]+$")


def job_arguments(args: list[str]) -> list[str]:
    """`desktop --run` 뒤에 붙은 run 옵션을 안에서 실행할 수 있게 검사한다. --yes는 안에서 붙이므로 뺀다."""
    args = [a for a in args if a not in ("--", "--yes")]
    bad = [a for a in args if not SAFE_ARG.match(a) or a == "--inside-desktop"]
    if bad:
        raise ValueError(f"run 옵션으로 쓸 수 없는 값입니다: {' '.join(bad)}")
    return args


def job_result(progress: dict, since: datetime) -> tuple[str, int | None]:
    """안에서 돌린 run의 진행 기록 → ("none" 아직 시작 기록 없음 | "running" | "finished", 종료 코드).
    since 이후에 시작한 run의 기록만 인정한다(지난 실행의 기록을 완료로 읽지 않는다)."""
    try:
        started = datetime.fromisoformat(progress["startedAt"])
    except (KeyError, ValueError, TypeError):
        return "none", None
    if progress.get("command") != "run" or started < since.astimezone():
        return "none", None
    if progress.get("state") == "finished":
        return "finished", int(progress.get("exitCode", EXIT_STOPPED))
    return "running", None


def write_job(archive: Path, state: str, **fields) -> None:
    """desktop --run의 단계를 기록한다: waiting_user(사용자 확인·암호 대기) → opening → running → finished/failed."""
    try:
        write_json(archive / JOB_FILE, {"state": state, "updatedAt": now_iso(), **fields})
    except OSError:
        pass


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


def wait_kakaotalk_inside() -> None:
    """안에서 run을 돌리기 전에 카카오톡이 뜨고 로그인된 화면이 준비되기를 기다린다. 못 기다려도 run이 화면을 확인하고 중단한다."""
    deadline = time.time() + INSIDE_KAKAOTALK_WAIT
    while not _kakaotalk_running() and time.time() < deadline:
        time.sleep(2)
    time.sleep(INSIDE_KAKAOTALK_GRACE)


def browser_opener(use_edge: bool):
    """고른 브라우저로 주소를 여는 함수. Edge가 없으면 기본 브라우저로 연다."""
    if use_edge:
        for name in ("ProgramFiles(x86)", "ProgramFiles"):
            edge = Path(os.environ.get(name, "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if edge.is_file():
                return lambda url: subprocess.Popen([str(edge), url])
    return webbrowser.open


def _start_inside(session: int, use_edge: bool, job: list[str] | None = None) -> None:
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
    if job is None:
        action.Arguments = f'/c ""{ROOT / "KakaoTalk-Archive.cmd"}" inside{" edge" if use_edge else ""}"'
    else:
        action.Arguments = f'/c ""{ROOT / "KakaoTalk-Archive.cmd"}" job {" ".join(job)}"'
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
        self.code = 0  # 연결 끊김 코드
        self.used_saved = False  # 저장한 암호로 연결했는가

    def _reject_saved(self) -> None:
        if not self.used_saved or self.logged_in:
            return
        self.used_saved = False
        try:
            credential.delete()
            _log("저장한 암호로 로그인하지 못해 지웠습니다. 다시 실행해 [P]로 저장하거나 직접 입력하세요.")
        except OSError as exc:
            _log(str(exc))

    def OnLogonError(self, this, error):
        _log(f"로그온 알림 (코드 {error})")
        if error in BAD_PASSWORD_LOGONS:
            self._reject_saved()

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
        self.disconnected, self.code = True, reason
        if reason in BAD_PASSWORD_DISCONNECTS:
            self._reject_saved()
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


def _set_icon(hwnd) -> None:
    """제목 표시줄과 작업 표시줄의 아이콘을 바꾼다. 읽지 못하면 Windows 기본 아이콘으로 둔다."""
    user32 = ctypes.WinDLL("user32")
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    for kind, metric in ((ICON_SMALL, SM_CXSMICON), (ICON_BIG, SM_CXICON)):
        size = user32.GetSystemMetrics(metric)
        icon = user32.LoadImageW(None, str(ICON), IMAGE_ICON, size, size, LR_LOADFROMFILE)
        if icon:
            user32.SendMessageW(hwnd, WM_SETICON, kind, icon)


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
    _set_icon(hwnd)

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


def _use_password(control, user: str, password: str) -> None:
    """연결하기 전에 저장한 계정과 암호를 컨트롤에 넘긴다."""
    import comtypes.client

    rdp = comtypes.client.GetModule(os.path.join(os.environ["SystemRoot"], "System32", "mstscax.dll"))
    control.UserName = user
    control.QueryInterface(rdp.IMsTscNonScriptable).ClearTextPassword = password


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

    def __init__(self, events, control, resume: int, use_edge: bool = False, job: list[str] | None = None, archive: Path | None = None) -> None:
        self.events, self.control, self.use_edge = events, control, use_edge
        self.job, self.archive = job, archive  # job: 안에서 돌릴 run 옵션(None이면 대시보드)
        self.job_since = datetime.now().astimezone()
        self.job_code: int | None = None  # 안에서 돌린 run의 종료 코드(끝나기 전에는 None)
        self.job_started_at: float | None = None
        self.child = resume  # 이 도구의 자식 세션(아직 없으면 NO_SESSION)
        self.started = resume != NO_SESSION  # 이어서 연결할 때는 안의 프로그램을 다시 켜지 않는다
        self.ready_since: float | None = None
        self.ending = False

    def tick(self) -> None:
        if self.job is not None and self.started and self.job_code is None:
            self._watch_job()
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
                _start_inside(child, self.use_edge, self.job)
                if self.job is None:
                    _log("분리 데스크톱에서 카카오톡과 대시보드를 켭니다.")
                else:
                    self.job_started_at = time.time()
                    _log("분리 데스크톱에서 카카오톡을 켜고 백업(run)을 실행합니다.")
                    write_job(self.archive, "running", exitCode=None)
            except Exception as exc:  # 켜지 못해도 연결은 유지하고 직접 할 일을 알린다
                _log(f"자동으로 켜지 못했습니다({exc}). 분리 데스크톱에서 KakaoTalk-Archive.cmd를 실행하세요: {ROOT}")
                if self.job is not None:
                    self._end_job(EXIT_STOPPED, "분리 데스크톱 안에서 run을 시작하지 못했습니다.")

    def _current_job(self) -> str:
        """지금 끝내면 중단되는 작업 이름(없으면 빈 문자열)."""
        if self.job is not None:
            return "백업(run)" if self.started and self.job_code is None else ""
        return _running_job(self.child)

    def _watch_job(self) -> None:
        state, code = job_result(read_json(self.archive / PROGRESS_FILE), self.job_since)
        if state == "finished":
            outcome = read_json(self.archive / PROGRESS_FILE).get("outcome") or {}
            text = f"안에서 돌린 백업(run)이 끝났습니다(종료 코드 {code})."
            if outcome.get("code") == LOGIN_CODE:
                text += (" 분리 데스크톱의 카카오톡에 로그인되어 있지 않아 백업하지 못했습니다. KakaoTalk-Archive-Desktop.cmd로 분리 데스크톱을 열어 "
                         "카카오톡에 로그인하고 자동 로그인을 켠 뒤 다시 실행하세요.")
            self._end_job(code, text)
        elif state == "none" and time.time() - (self.job_started_at or time.time()) > JOB_START_WAIT:
            self._end_job(EXIT_STOPPED, f"안에서 run이 {JOB_START_WAIT}초 안에 시작하지 않았습니다(카카오톡 로그인·uv 설치를 분리 데스크톱 안에서 확인하세요).")

    def _end_job(self, code: int, text: str) -> None:
        """run이 끝났거나 시작하지 못했다: 결과를 기록하고 창을 닫아 분리 데스크톱을 끝낸다."""
        self.job_code, self.ending = code, True
        _log(text)
        write_job(self.archive, "finished" if self.job_started_at else "failed", exitCode=code, message=text)
        _set_window_title(JOB_DONE_TITLE)
        user32 = ctypes.WinDLL("user32")
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW(self.events.hwnd, WM_CLOSE, 0, 0)

    def may_close(self) -> bool:
        if self.ending:  # 작업이 끝나 우리가 닫는 것이다
            return True
        if self.events.disconnected or self.child == NO_SESSION:
            return True
        _log("창 닫기를 눌렀습니다. 끝낼지 묻습니다.")
        self.ending = _ask(_end_question(self._current_job(), disconnected=False))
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
            if self.job is not None and self.job_code is None and self.started and self.events.disconnected:
                _log("연결이 끊겼지만 분리 데스크톱 안의 백업(run)은 계속됩니다. 끝나면 status --json으로 확인하고, 분리 데스크톱은 연결해서 끝내세요.")
                return
            job = self._current_job()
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

    hangul = {"ㅠ": "b", "ㅜ": "n", "ㅔ": "p"}  # 한글 입력 상태에서 누른 B·N·P
    while True:
        pressed = msvcrt.getwch()
        if pressed in ("\x00", "\xe0"):  # 방향키·기능키는 두 글자로 온다
            msvcrt.getwch()
            continue
        key = {"\r": "enter", "\x03": "n", "\x1b": "n"}.get(pressed) or hangul.get(pressed, pressed.lower())
        if key == "enter" or key in choices:
            return key


def _password_line(saved: bool) -> str:
    if saved:
        return "[P] 저장한 Windows 암호 지우기"
    return "[P] Windows 암호를 저장해 다음부터 입력하지 않기(같은 계정의 다른 프로그램도 읽을 수 있습니다)"


def _toggle_password(saved: bool) -> None:
    try:
        if saved:
            credential.delete()
            _log("저장한 암호를 지웠습니다.")
        elif entered := credential.prompt():
            credential.save(*entered)
            _log("암호를 저장했습니다. 틀린 암호면 연결할 때 지웁니다.")
    except OSError as exc:
        _log(str(exc))


def _confirm_job(resume: bool, job: list[str], saved: bool) -> str:
    """에이전트가 요청한 백업의 확인. "enter"(시작) / "p"(암호 저장·지우기) / "n"(취소)."""
    print("\n분리 데스크톱을 열고 그 안에서 카카오톡을 켜 백업(run)을 실행합니다. 끝나면 분리 데스크톱도 끝납니다.\n"
          f"  run 옵션: {' '.join(job) or '(없음)'}\n"
          "  - 기존 화면의 카카오톡이 로그아웃될 수 있습니다.\n"
          + ("  - 저장한 Windows 암호로 로그인합니다.\n" if saved else "  - 분리 데스크톱 창이 뜨면 Windows 암호를 직접 입력하세요.\n")
          + ("  - 켜 둔 분리 데스크톱이 있어 그 안에서 실행합니다.\n" if resume else "") +
          f"\n[Enter] 시작   [N] 취소\n{_password_line(saved)}", flush=True)
    return _key("pn")


def _confirm_start(resume: bool, saved: bool) -> str:
    """무엇이 켜지는지 알리고 고르게 한다. "enter"(열기) / "b"(Edge로 열기) / "p"(암호 저장·지우기) / "n"(취소)."""
    if resume:
        print(f"켜 둔 분리 데스크톱에 다시 연결합니다.\n\n[Enter] 연결   [N] 취소\n{_password_line(saved)}", flush=True)
        return _key("pn")
    print("\n분리 데스크톱을 열고 그 안에서 다음을 켭니다.\n\n"
          "  1. 카카오톡 (기존 화면의 카카오톡이 로그아웃될 수 있습니다.)\n"
          "  2. KakaoTalk-Archive.cmd\n"
          "  3. 대시보드 웹페이지 (기본 브라우저)\n\n"
          "분리 데스크톱 창을 닫거나, 연결 끊기를 하여 종료할 수 있습니다.\n\n"
          f"[Enter] 바로 열기   [B] Edge 브라우저로 열기   [N] 취소\n{_password_line(saved)}", flush=True)
    return _key("bpn")


def open_desktop(job: list[str] | None = None, archive: Path | None = None) -> int:
    """분리 데스크톱 창을 열고 닫힐 때까지 기다린다. job이 있으면 안에서 그 옵션으로 run을 돌리고, 끝나면 분리 데스크톱을 끝내며 run의 종료 코드를 돌려준다."""
    lock = _try_lock(LOG_DIR / DESKTOP_LOCK)
    if lock is None:
        print("분리 데스크톱 창이 이미 열려 있습니다. 작업 표시줄에서 확인하세요.", flush=True)
        return EXIT_STOPPED
    with lock:
        log = LOG_DIR / DESKTOP_LOG
        if log.exists() and log.stat().st_size > DESKTOP_LOG_LIMIT:
            log.unlink()
        _log(f"---- {datetime.now():%Y-%m-%d} 분리 데스크톱 실행")
        return _open(job, archive)


def _open(job: list[str] | None = None, archive: Path | None = None) -> int:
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
        if job is not None:
            write_job(archive, "failed", exitCode=EXIT_STOPPED, message=message)
            return EXIT_STOPPED
        return EXIT_PROBLEM
    resume = action == "resume"
    if job is not None:
        _set_window_title(JOB_TITLE)
        write_job(archive, "waiting_user", savedPassword=credential.load() is not None,
                  message="검은 창에서 Enter를 눌러야 합니다. 저장한 암호가 없으면 분리 데스크톱 창에서 Windows 암호도 입력합니다.")
    while True:
        saved = credential.load() is not None
        choice = _confirm_job(resume, job, saved) if job is not None else _confirm_start(resume, saved)
        if choice != "p":
            break
        _toggle_password(saved)
    if choice == "n":
        _log("열지 않았습니다.")
        if job is not None:
            write_job(archive, "failed", exitCode=EXIT_STOPPED, message="사용자가 취소했습니다.")
        return EXIT_STOPPED
    if not resume:
        if problem := _close_dashboard():
            _log(problem)
            if job is not None:
                write_job(archive, "failed", exitCode=EXIT_STOPPED, message=problem)
                return EXIT_STOPPED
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
        session = _Session(events, control, child if resume else NO_SESSION, choice == "b", job, archive)
        callbacks = _confirm_close(hwnd, session.may_close), _on_console_close(session)
        stored = credential.load()
        if stored:
            events.used_saved = True
            _use_password(control, *stored)
        if job is not None:
            write_job(archive, "opening", savedPassword=bool(stored),
                      message="저장한 암호로 연결합니다." if stored else "분리 데스크톱 창에서 Windows 암호를 입력하면 이어서 진행합니다.")
        _log("분리 데스크톱에 연결합니다. " + ("저장한 암호로 로그인합니다." if stored else "Windows 암호를 물으면 직접 입력하세요."))
        control.Connect()
        _pump(hwnd, session.tick)
        session.finish()
    except (OSError, comtypes.COMError) as exc:
        _log(f"분리 데스크톱을 열지 못함: {exc}")
        if job is not None:
            write_job(archive, "failed", exitCode=EXIT_PROBLEM, message=str(exc))
        return EXIT_PROBLEM
    del connection, callbacks  # 창이 닫힐 때까지 이벤트 연결과 콜백을 유지한다
    if session.child == NO_SESSION:
        problem = login_failure(events.code)
        _log(problem)
        if job is not None:
            write_job(archive, "failed", exitCode=EXIT_STOPPED, message=problem)
            return EXIT_STOPPED
        return EXIT_PROBLEM
    if job is not None:
        if session.job_code is None:  # run이 끝나기 전에 사용자가 창을 닫았다
            write_job(archive, "failed", exitCode=EXIT_STOPPED, message="백업(run)이 끝나기 전에 분리 데스크톱이 닫혔습니다. status --json으로 상태를 확인하세요.")
            _log("백업(run)이 끝나기 전에 분리 데스크톱이 닫혔습니다.")
            return EXIT_STOPPED
        return session.job_code
    return EXIT_OK
