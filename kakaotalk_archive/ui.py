"""카카오톡 PC 목록 순회와 대화 내보내기(UI 자동화). 규칙은 docs/findings.md.

입력은 검색창과 저장 대화상자의 파일 이름 칸에만 한다. 대화방 입력창에는 입력하지 않는다.
안읽음 방은 열지 않는다(열면 읽음 처리된다).
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import time
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PIL import Image
from pywinauto import Desktop, keyboard, mouse

from .control import STOP_REASON, TIME_LIMIT_REASON, RunControl
from .parser import newest_message_time_of_file
from .walk_policy import CONSECUTIVE, FailureStreak, StopRule

WM_CLOSE = 0x0010
GA_ROOT = 2
FAILURE_IMAGE = Path(__file__).resolve().parent.parent / "logs" / "ui_failure.png"  # 디버그 모드에서 남기는, 실패 때 순회가 본 화면
SKIP_IMAGE = FAILURE_IMAGE.with_name("ui_skip.png")  # 디버그 모드에서 남기는, 방향키를 한 번 더 누르기 직전 화면
ROOM_CLASS = "EVA_Window_Dblclk"
LIST_CLASS = "EVA_VH_ListControl_Dblclk"
SAVE_DIALOG_TITLE = "다른 이름으로 저장"

BASE_WIDTH = 392  # 아래 좌표를 확인한 창 폭(배율 100%의 픽셀). 실행 때 모니터 배율만큼 곱한 폭으로 창을 맞춘다
_scale = 1.0  # 메인 창이 있는 모니터의 배율(1.0 = 100%). 클릭 좌표는 곱하고 화면 이미지는 나눠 100% 기준으로 환산한다

# 화면 좌표: 창 모서리 기준 고정 오프셋(창 폭 392px, 배율 100%에서 확인). 클릭 지점은 (x, y), 검사 영역은 (왼, 위, 오른, 아래).
CLICK_CHAT_ICON = (32, 117)  # 왼쪽 칼럼의 채팅 아이콘(이미 채팅 탭이어도 무해)
CLICK_CHAT_TAB = (87, 57)  # 상단의 '채팅'(오픈채팅 탭이 선택된 경우)
CLICK_SEARCH_CLOSE = (362, 103)  # 검색창 오른쪽의 X
CLICK_FILTER = {"all": (115, 95), "unread": (160, 95)}
BOX_FILTER = {"all": (100, 82, 132, 108), "unread": (146, 82, 176, 108)}  # 선택된 필터는 어둡다
BOX_CHAT_TAB = (86, 48, 120, 68)  # '채팅' 탭 글자(선택되면 어둡다)
BOX_OPEN_CHAT_TAB = (152, 48, 222, 68)  # '오픈채팅' 탭 글자(선택되면 어둡다)
BOX_SEARCH_TEXT = (354, 95, 370, 111)  # 검색어가 입력된 검색창의 X 아이콘
BOX_LIST_SHIFTED = (100, 137, 132, 165)  # 검색창이 열려 목록이 아래로 밀렸을 때 필터 줄이 있는 자리


class UiError(RuntimeError):
    """UI가 예상과 달라 안전하게 이어갈 수 없을 때."""


class LoginRequired(UiError):
    """카카오톡 메인 창이 없다(로그인되어 있지 않거나 창을 닫았다)."""


@dataclass
class ExportResult:
    """방을 열어 내보낸 결과의 공통 부분."""

    exported: list[Path] = field(default_factory=list)
    export_failures: list[str] = field(default_factory=list)  # 방은 열었지만 저장하지 못한 방의 제목
    unopened: int = 0  # 방을 열지 못해 이름을 알 수 없는 행 수(순서가 바뀌므로 행 번호는 기록하지 않는다)
    aborted: str = ""  # 연속 실패 등으로 중단한 이유

    @property
    def failures(self) -> int:
        return len(self.export_failures) + self.unopened

    def record_failure(self, title: str, note: str, where: str, log) -> None:
        """내보내기 실패 하나를 세고 로그에 남긴다. title이 있으면 방은 열었지만 저장하지 못한 것, 없으면 방을 열지 못한 것."""
        if title:
            self.export_failures.append(title)
            log(f"  실패(저장): {where} '{title}' (내보내기 파일을 저장하지 못함)")
        else:
            self.unopened += 1
            log(f"  실패(열기): {where} (기술적 이유로 방 이름은 확인 불가)")
            log(f"    확인 정보: {note}")


@dataclass
class WalkResult(ExportResult):
    rows: int = 0
    skipped_unread: int = 0
    finished: bool = False  # 목록 끝까지 갔는가
    stopped_by_rule: bool = False  # 지난번 기준 시각 이전의 방이 연달아 나와 멈췄는가


@dataclass
class UnreadResult(ExportResult):
    rounds: int = 0  # 안읽음 탭을 위에서부터 처리한 횟수(그 사이 새 대화가 오면 다시 한다)
    emptied: bool = False  # 안읽음 탭이 비었는가


@dataclass
class Selection:
    """목록에서 지금 선택된 행. band가 None이면 선택 띠가 없다(빈 목록 등)."""

    img: object
    band: tuple[int, int] | None
    fp: str | None  # 행 모양의 지문. 선택이 움직였는지 비교한다


# --- 화면 읽기 -------------------------------------------------------------------------------

MIN_BAND_HEIGHT = 20  # 선택 띠는 행 높이(약 70px)라서 이보다 얇은 회색 줄(예: 광고 영역 경계선)은 띠가 아니다


def _selected_band(img):
    """목록 오른쪽 가장자리 열에서 선택 행의 회색 띠 (위, 아래) y. 없으면 None(빈 목록 등)."""
    px = img.convert("RGB").load()
    x = img.size[0] - 20  # 목록 오른쪽 가장자리(스크롤바 안쪽). 창 너비는 사용자가 바꾼다
    runs, start, end = [], None, None
    for y in range(110, min(img.size[1], 800)):
        if not all(abs(px[x, y][c] - 235) <= 6 for c in range(3)):
            continue
        if start is None:
            start = end = y
        elif y - end > 3:  # 글자 사이 2px 틈은 같은 띠로 본다
            runs.append((start, end))
            start = end = y
        else:
            end = y
    if start is not None:
        runs.append((start, end))
    return next((run for run in runs if run[1] - run[0] + 1 >= MIN_BAND_HEIGHT), None)  # 첫 띠만 쓴다


def _is_unread(img, band) -> bool:
    px = img.convert("RGB").load()
    for y in range(band[0], band[1] + 1):
        for x in range(img.size[0] - 70, img.size[0] - 2):
            r, g, b = px[x, y][:3]
            if r > 230 and 60 < g < 120 and b < 90:
                return True
    return False


def _dark_fraction(img, box, threshold=120) -> float:
    px = img.convert("RGB").load()
    pixels = [px[x, y] for x in range(box[0], box[2]) for y in range(box[1], box[3])]
    return sum(sum(p) / 3 < threshold for p in pixels) / len(pixels)


def _fingerprint(img, band) -> str:
    return hashlib.md5(img.crop((66, band[0], img.size[0] - 5, band[1] + 1)).tobytes()).hexdigest()


def _to_baseline(img, scale: float):
    """배율 scale로 찍힌 화면 이미지를 100% 크기로 줄인다(좌표 상수와 화면 분석이 100% 기준이다)."""
    if scale == 1:
        return img
    return img.resize((round(img.width / scale), round(img.height / scale)), Image.LANCZOS)


def _capture(main):
    return _to_baseline(main.capture_as_image(), _scale)


def _read_selection(main) -> Selection:
    img = _capture(main)
    band = _selected_band(img)
    return Selection(img, band, _fingerprint(img, band) if band else None)


# --- 창·키보드 조작 --------------------------------------------------------------------------

@contextmanager
def _kakaotalk_window(inbox: Path, log):
    """순회 준비(DPI 설정, 내보내기 폴더, 메인 창 폭 맞춤)를 하고 메인 창을 내준다. 끝나면 창을 원래 위치·크기로 되돌린다."""
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    inbox.mkdir(parents=True, exist_ok=True)
    main = _main_window()
    restore = _fit_window(main, log)
    try:
        yield main
    finally:
        restore()


def _monitor_scale(main) -> float:
    """메인 창이 있는 모니터의 배율(1.0 = 100%). 읽지 못하면 1.0."""
    user32 = ctypes.windll.user32
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    monitor = user32.MonitorFromWindow(main.handle, 2)  # MONITOR_DEFAULTTONEAREST
    dpi_x, dpi_y = wintypes.UINT(), wintypes.UINT()
    if ctypes.windll.shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) != 0 or not dpi_x.value:  # 0 = 유효 DPI
        return 1.0
    return dpi_x.value / 96


def _fit_window(main, log):
    """창 폭을 좌표를 확인한 폭(배율만큼 환산)으로 맞추고, 원래대로 되돌리는 함수를 돌려준다. 맞추지 못하면 경고만 남기고 이어간다."""
    global _scale
    user32 = ctypes.windll.user32
    _scale = _monitor_scale(main)
    was_zoomed = bool(user32.IsZoomed(main.handle))
    if was_zoomed or user32.IsIconic(main.handle):
        user32.ShowWindow(main.handle, 9)  # SW_RESTORE: 최대화·최소화 상태에서는 크기를 맞출 수 없다
        time.sleep(0.5)
    r = main.rectangle()
    left, top, width, height = r.left, r.top, r.width(), r.height()
    target = round(BASE_WIDTH * _scale)
    if width != target:
        user32.MoveWindow(main.handle, left, top, target, height, True)
        time.sleep(0.8)
    actual = main.rectangle().width()
    percent = round(_scale * 100)
    if actual == target:
        log(f"  카카오톡 창: 배율 {percent}%, 폭 {actual}px" + (f"로 맞춤(원래 {width}px)" if width != target else ""))
    else:
        log(f"  경고: 카카오톡 창 폭을 {target}px(배율 {percent}%)로 맞추지 못함(현재 {actual}px). 클릭 위치가 어긋나 실패할 수 있음")

    def restore() -> None:
        try:
            put_back()
        except Exception as exc:  # 카카오톡이 종료된 경우. 여기서 예외를 내면 그때까지의 순회 결과를 잃는다
            log(f"  알림: 카카오톡 창을 원래 크기로 되돌리지 못함 ({exc})")

    def put_back() -> None:
        user32.MoveWindow(main.handle, left, top, width, height, True)
        if was_zoomed:
            user32.ShowWindow(main.handle, 3)  # SW_MAXIMIZE
        time.sleep(0.5)
        now = main.rectangle()
        if not was_zoomed and (now.width(), now.height()) != (width, height):  # 카카오톡이 아주 큰 크기 요청을 그대로 받지 않는다
            log(f"  알림: 카카오톡 창을 원래 크기({width}×{height})로 되돌리지 못함(현재 {now.width()}×{now.height()})")

    return restore


def _main_window():
    wins = [w for w in Desktop(backend="uia").windows(class_name=ROOM_CLASS) if w.is_visible() and w.window_text() == "카카오톡"]
    if not wins:
        raise LoginRequired("카카오톡 메인 창을 찾지 못함 (로그인·창 표시 상태를 확인)")
    return wins[0]


def kakaotalk_version() -> str:
    """카카오톡 PC 메인 창을 연 프로그램 파일의 버전(예: 4.5.1.4511). 읽지 못하면 '확인 못함'."""
    try:
        kernel32, version = ctypes.windll.kernel32, ctypes.windll.version
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x1000, False, _main_window().process_id())  # PROCESS_QUERY_LIMITED_INFORMATION
        try:
            path, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
            if not kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
                return "확인 못함"
        finally:
            kernel32.CloseHandle(handle)
        length = version.GetFileVersionInfoSizeW(path.value, None)
        data = ctypes.create_string_buffer(length)
        info, info_len = ctypes.c_void_p(), wintypes.UINT()
        if not length or not version.GetFileVersionInfoW(path.value, 0, length, data) or not version.VerQueryValueW(data, "\\", ctypes.byref(info), ctypes.byref(info_len)):
            return "확인 못함"
        fields = ctypes.cast(info, ctypes.POINTER(ctypes.c_uint32 * 4)).contents  # VS_FIXEDFILEINFO의 앞 4칸(서명, 구조 버전, 파일 버전 상위·하위)
        return f"{fields[2] >> 16}.{fields[2] & 0xFFFF}.{fields[3] >> 16}.{fields[3] & 0xFFFF}"
    except (UiError, OSError, ValueError, AttributeError):
        return "확인 못함"


def _window_at(point: tuple[int, int]) -> tuple[int | None, int, str]:
    """화면 좌표에 보이는 최상위 창의 (핸들, 프로세스 ID, 클래스 이름)."""
    user32 = ctypes.WinDLL("user32")  # pywinauto와 공유하는 windll의 인자 형식을 바꾸지 않는다
    user32.WindowFromPoint.argtypes, user32.WindowFromPoint.restype = [wintypes.POINT], wintypes.HWND
    user32.GetAncestor.argtypes, user32.GetAncestor.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
    handle = user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(*point)), GA_ROOT)
    pid, name = wintypes.DWORD(), ctypes.create_unicode_buffer(128)
    user32.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(pid))
    user32.GetClassNameW(wintypes.HWND(handle), name, 128)
    return handle, pid.value, name.value


def _blocker(main, point: tuple[int, int]) -> str | None:
    """point를 클릭하면 메인 창이 아닌 곳이 눌리는 경우 그 창의 클래스 이름. 눌러도 되면 None."""
    handle, pid, name = _window_at(point)
    if handle == main.handle or (pid == main.process_id() and name != ROOM_CLASS):  # 카카오톡의 말풍선·알림 창은 둔다
        return None
    return name or "화면 밖"


def _screen_point(main, at: tuple[int, int]) -> tuple[int, int]:
    r = main.rectangle()
    return r.left + round(at[0] * _scale), r.top + round(at[1] * _scale)


def _click(main, at: tuple[int, int]) -> None:
    point = _screen_point(main, at)
    if _blocker(main, point) is not None:
        main.set_focus()  # 앞으로 가져온 뒤 한 번 더 본다
        time.sleep(0.5)
        if (name := _blocker(main, point)) is not None:
            raise UiError(f"카카오톡 창이 다른 창에 가려져 있음 (가린 창: {name})")
    mouse.click(coords=point)
    time.sleep(0.8)


def _is_elevated(pid: int) -> str:
    """프로세스가 관리자 권한인지. 카카오톡만 관리자면 Windows가 클릭·키 입력을 막는다."""
    kernel32, advapi32 = ctypes.WinDLL("kernel32"), ctypes.WinDLL("advapi32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    process = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return "확인 못함"
    token, value, size = wintypes.HANDLE(), wintypes.DWORD(), wintypes.DWORD()
    try:
        if not advapi32.OpenProcessToken(process, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
            return "확인 못함"
        ok = advapi32.GetTokenInformation(token, 20, ctypes.byref(value), 4, ctypes.byref(size))  # TokenElevation
        kernel32.CloseHandle(token)
        return ("관리자" if value.value else "일반") if ok else "확인 못함"
    finally:
        kernel32.CloseHandle(process)


def _log_failure_state(main, log, debug: bool) -> None:
    """화면을 읽지 못해 중단할 때 원인을 가릴 정보를 남긴다. 화면 이미지는 채팅 목록이 보이므로 디버그 모드에서만 저장한다.
    진단이 실패해도 원래 오류를 가리지 않는다."""
    try:
        r = main.rectangle()
        user32 = ctypes.windll.user32
        log(f"  진단: 화면 {user32.GetSystemMetrics(0)}x{user32.GetSystemMetrics(1)}, 원격 세션 {'예' if user32.GetSystemMetrics(0x1000) else '아니오'}, "
            f"창 위치 ({r.left},{r.top}) 크기 {r.width()}x{r.height()}")
        log(f"  진단: 권한 카카오톡 {_is_elevated(main.process_id())} / 이 작업 {_is_elevated(os.getpid())}, "
            f"클릭 지점을 가린 창 {_blocker(main, _screen_point(main, CLICK_FILTER['all'])) or '없음'}")
        if not debug:
            log("  진단: 디버그 모드를 켜고 다시 실행하면 실패한 화면을 저장합니다.")
            return
        FAILURE_IMAGE.parent.mkdir(parents=True, exist_ok=True)
        _capture(main).save(FAILURE_IMAGE)
        log(f"  진단: 화면을 {FAILURE_IMAGE}에 저장함 (채팅 목록이 보이므로 공유할 때 주의)")
    except Exception as exc:
        log(f"  진단: 화면 상태를 다 읽지 못함 ({exc})")


def _prepare_list(main, log, debug: bool) -> None:
    try:
        ensure_all_tab(main)
    except UiError:
        _log_failure_state(main, log, debug)
        raise


def _park_mouse(main) -> None:
    """호버 띠가 생기지 않게 마우스를 목록 밖으로 치운다."""
    r = main.rectangle()
    mouse.move(coords=(r.left + round(30 * _scale), r.top + round(700 * _scale)))


def _wait(predicate, timeout: float, step: float = 0.2):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if (value := predicate()):
            return value
        time.sleep(step)
    return None


def _post_close(handle) -> None:
    ctypes.windll.user32.PostMessageW(handle, WM_CLOSE, 0, 0)


def _focus_list(main) -> None:
    try:
        main.descendants(class_name=LIST_CLASS)[0].set_focus()
    except Exception as exc:  # 포커스를 못 잡으면 키 입력이 엉뚱한 곳으로 가므로 중단한다
        raise UiError(f"방 목록에 포커스를 두지 못함: {exc}") from exc


def _go_top(main, settle: float = 0.6) -> None:
    _focus_list(main)
    keyboard.send_keys("{HOME}")
    time.sleep(settle)


def ensure_all_tab(main) -> None:
    """카카오톡을 '채팅' 탭의 '전체' 목록으로 맞춘다. 맞추지 못하면 UiError."""
    main.set_focus()
    time.sleep(0.5)
    _click(main, CLICK_CHAT_ICON)
    img = _capture(main)
    if _dark_fraction(img, BOX_SEARCH_TEXT) > 0.03:  # 검색어가 입력된 검색창(필터 줄이 사라진 상태): 오른쪽 X로 닫는다
        _click(main, CLICK_SEARCH_CLOSE)
        img = _capture(main)
    if _dark_fraction(img, BOX_LIST_SHIFTED) > 0.5 and _dark_fraction(img, BOX_FILTER["all"]) < 0.3:
        _click(main, CLICK_SEARCH_CLOSE)  # 검색창이 열려 있으면 레이아웃이 아래로 밀려 좌표가 어긋난다: 오른쪽의 X로 닫는다
        img = _capture(main)
    if _dark_fraction(img, BOX_CHAT_TAB) < 0.1 or _dark_fraction(img, BOX_OPEN_CHAT_TAB) > 0.05:
        _click(main, CLICK_CHAT_TAB)
        img = _capture(main)
    if _dark_fraction(img, BOX_FILTER["all"]) < 0.5:
        _click(main, CLICK_FILTER["all"])
        img = _capture(main)
    if _dark_fraction(img, BOX_CHAT_TAB) < 0.1 or _dark_fraction(img, BOX_FILTER["all"]) < 0.5:
        raise UiError("'채팅 - 전체' 탭으로 맞추지 못함 (창이 가려졌거나 화면 표시가 기준과 다름)")


def _set_filter(main, which: str) -> None:
    """'전체' 또는 '안읽음' 필터로 바꾼다. 맞추지 못하면 UiError."""
    if _dark_fraction(_capture(main), BOX_FILTER[which]) < 0.5:
        _click(main, CLICK_FILTER[which])
    if _dark_fraction(_capture(main), BOX_FILTER[which]) < 0.5:
        raise UiError(f"'{'전체' if which == 'all' else '안읽음'}' 필터로 바꾸지 못함")


# --- 방 열기·저장·닫기 -----------------------------------------------------------------------

_reused: set[int] = set()  # 이미 열려 있어서 그대로 쓴 방 창(작업 뒤 닫을 때 로그로 알린다)


def _foreground_room(main):
    """지금 맨 앞에 있는 방 창(메인 창 제외). 없으면 None."""
    handle = ctypes.windll.user32.GetForegroundWindow()
    for w in Desktop(backend="uia").windows(class_name=ROOM_CLASS):
        if w.handle == handle and w.handle != main.handle and w.is_visible() and w.window_text():
            return w
    return None


def _open_selected(main):
    """선택된 행에서 Enter로 방 창을 연다. 이미 열려 있는 방은 새 창이 생기지 않고 그 창이 앞으로 오므로 그 창을 쓴다."""
    before = {w.handle for w in Desktop(backend="uia").windows(class_name=ROOM_CLASS)}
    keyboard.send_keys("{ENTER}")

    def room():
        for w in Desktop(backend="uia").windows(class_name=ROOM_CLASS):
            if w.handle not in before and w.is_visible() and w.window_text():
                return w
        return _foreground_room(main)

    found = _wait(room, 4.0)
    if found is not None and found.handle in before:
        _reused.add(found.handle)
        print("  이미 열려 있던 방 창을 사용합니다(작업 뒤 닫습니다)")
    return found


def _open_failure_note(main) -> str:
    """방 창이 열리지 않았을 때 원인을 가리기 위한 화면 상태 한 줄."""
    handle = ctypes.windll.user32.GetForegroundWindow()
    name = ctypes.create_unicode_buffer(64)
    ctypes.windll.user32.GetClassNameW(handle, name, 64)
    rooms = [w for w in Desktop(backend="uia").windows(class_name=ROOM_CLASS) if w.handle != main.handle and w.is_visible()]
    return (f"방 창 {len(rooms)}개 열려 있음, 전면 창 {'카카오톡 메인' if handle == main.handle else name.value or '알 수 없음'}, "
            f"메인 창 {'최소화됨' if ctypes.windll.user32.IsIconic(main.handle) else '표시됨'}")


def _open_row(main):
    return _open_selected(main) or _open_selected(main)  # 일시적으로 안 열리면 한 번 더


def _set_file_name(dialog, path: str) -> bool:
    """저장 대화상자의 파일 이름 칸에 path를 넣고 그대로 들어갔는지 돌려준다.
    키를 하나씩 치면 분리 데스크톱에서 글자가 빠졌으므로 칸의 값을 한 번에 바꾼다."""
    edit = next((c for c in dialog.descendants(class_name="Edit") if c.is_visible()), None)
    if edit is None:
        return False
    edit.set_edit_text(path)
    return edit.window_text() == path


def _export(room, target: Path) -> tuple[bool, bool]:
    """방 창에서 Ctrl+S로 대화를 target에 저장한다. (저장됨, 저장 대화상자를 봤는지)를 돌려준다.
    대화상자를 못 본 경우에만 다시 시도해야 한다(저장이 이미 시작됐으면 Ctrl+S를 또 누르면 안 된다)."""
    room.set_focus()
    time.sleep(0.4)
    keyboard.send_keys("^s")
    dialog = _wait(lambda: next(iter(Desktop(backend="win32").windows(title=SAVE_DIALOG_TITLE)), None), 4.0)
    if dialog is None:
        return False, False
    time.sleep(0.8)  # 대화상자 입력칸이 준비되기를 기다린다
    if not _set_file_name(dialog, str(target.resolve())):
        return False, True  # 다른 이름으로 저장하지 않게 Enter를 누르지 않는다(대화상자는 호출한 쪽이 닫는다)
    keyboard.send_keys("{ENTER}")

    def stable():
        if not target.exists():
            return False
        size = target.stat().st_size
        time.sleep(1.0)
        return size > 0 and size == target.stat().st_size

    return bool(_wait(stable, 90.0, 0.5)), True  # 큰 방은 저장에 오래 걸린다


def _recover(main, focus=None) -> None:
    """남은 저장 대화상자·방 창을 닫고 목록에 포커스를 되돌린다(열기·저장이 실패한 뒤 키 입력이 엉뚱한 곳으로 가지 않게)."""
    for dialog in Desktop(backend="win32").windows(title=SAVE_DIALOG_TITLE):
        _post_close(dialog.handle)
    closed = 0
    for win in Desktop(backend="uia").windows(class_name=ROOM_CLASS):
        if win.handle != main.handle and win.is_visible():
            _post_close(win.handle)
            closed += 1
    if closed:
        print(f"  열려 있던 방 창 {closed}개를 닫았습니다")
    time.sleep(0.6)
    main.set_focus()
    (focus or _focus_list)(main)


def _close(room) -> None:
    _post_close(room.handle)  # 완료 팝업이 있으면 close()가 실패한다
    if not _wait(lambda: not ctypes.windll.user32.IsWindow(room.handle), 5.0):
        raise UiError("방 창을 닫지 못함 (완료 팝업이 남았을 수 있음)")
    if room.handle in _reused:
        _reused.discard(room.handle)
        print("  이미 열려 있던 방 창을 닫았습니다")


def _save_and_close(main, room, target: Path, focus=None) -> bool:
    ok, seen = _export(room, target)
    if not ok and not seen:
        ok, seen = _export(room, target)  # 저장 대화상자가 안 뜬 경우에만 한 번 더
    if not ok:
        _recover(main, focus)
    _close(room)
    (focus or _focus_list)(main)
    return ok


def _export_selected(main, target: Path, focus=None) -> tuple[bool, str, str]:
    """선택된 행의 방을 열어 target으로 내보내고 닫는다. (저장됨, 방 제목, 열지 못했을 때의 화면 상태)를 돌려준다."""
    room = _open_row(main)
    if room is None:
        note = _open_failure_note(main)
        _recover(main, focus)
        return False, "", note
    title = room.window_text()
    return _save_and_close(main, room, target, focus), title, ""


# --- 순회 ------------------------------------------------------------------------------------

def _step_past_blank(main, log, debug: bool, row: int) -> Selection:
    """아래로 내려갔는데 선택 표시가 없다. 특정 방 아래에서는 표시 없는 칸이 하나 있어 한 번 더 눌러야 다음 방이 선택된다.
    화면이 늦게 그려진 경우에 방을 건너뛰지 않도록 잠시 기다려 다시 본 뒤에 누른다."""
    time.sleep(0.6)
    sel = _read_selection(main)
    if sel.band is not None:
        return sel
    log(f"  목록 {row}번째 방 다음에서 선택 표시가 없어 아래 방향키를 한 번 더 누릅니다.")
    if debug:
        try:
            SKIP_IMAGE.parent.mkdir(parents=True, exist_ok=True)
            _capture(main).save(SKIP_IMAGE)
            log(f"  진단: 화면을 {SKIP_IMAGE}에 저장함 (채팅 목록이 보이므로 공유할 때 주의)")
        except Exception as exc:  # 진단이 실패해도 순회는 이어 간다
            log(f"  진단: 화면을 저장하지 못함 ({exc})")
    keyboard.send_keys("{DOWN}")
    time.sleep(0.6)
    return _read_selection(main)


def _abort_walk(main, exc: Exception, log, debug: bool) -> str:
    """순회 도중의 오류를 중단 이유로 바꾸고 진단을 남긴다."""
    if not ctypes.windll.user32.IsWindow(main.handle):
        log("  진단: 카카오톡 창이 없어 화면은 저장할 수 없습니다.")
        return "카카오톡이 종료됨 (메인 창이 사라짐)"
    _log_failure_state(main, log, debug)
    return str(exc) if isinstance(exc, UiError) else f"화면 조작 중 오류: {type(exc).__name__}: {exc}"

def _find_selection_again(main) -> Selection | None:
    """선택 띠가 안 보인다: 화면이 덜 그려졌거나 목록이 포커스를 잃은 것일 수 있어 목록을 다시 잡고 읽어 본다. 끝내 없으면 None.
    행을 건너뛰지 않도록 이동 키는 누르지 않는다."""
    for _ in range(3):
        _recover(main)
        time.sleep(0.6)
        sel = _read_selection(main)
        if sel.band is not None:
            return sel
    return None

def _recheck_end(main, previous_fp: str) -> Selection | None:
    """선택이 안 움직였다: 진짜 끝이거나 포커스를 잃은 것. 복구하고 다시 눌러 보며, 끝내 안 움직이면 None(끝)."""
    for _ in range(3):
        _recover(main)
        keyboard.send_keys("{DOWN}")
        time.sleep(0.6)
        sel = _read_selection(main)
        if sel.band is not None and sel.fp != previous_fp:
            return sel
    return None


def _file_prefix() -> str:
    """이번 순회의 내보내기 파일 이름 앞에 붙인다. 중단되어 보관 중인 이전 파일을 덮어쓰지 않게 한다."""
    return f"{datetime.now():%y%m%d%H%M%S}"


def walk_and_export(inbox: Path, limit: int | None = None, log=print, max_seconds: float | None = None,
                    stop_rule: StopRule | None = None, control: RunControl | None = None) -> WalkResult:
    """'전체' 탭 목록을 Home부터 한 행씩 내려가며 안읽음이 아닌 방을 inbox/<번호>.txt로 내보낸다.
    stop_rule이 있으면 내보낸 방의 가장 최근 메시지 시각으로 어디서 멈출지 판단한다(없으면 끝까지).
    control이 있으면 진행 상황을 기록하고, 멈춤 신호가 오면 처리 중이던 방까지 마치고 멈춘다."""
    control = control or RunControl()
    with _kakaotalk_window(inbox, log) as main:
        _prepare_list(main, log, control.debug)
        result = WalkResult()

        def progress() -> None:
            control.stage("walk", rows=result.rows, exported=len(result.exported), skippedUnread=result.skipped_unread, failures=result.failures,
                          unchanged=stop_rule.unchanged if stop_rule else 0, unchangedLimit=CONSECUTIVE, autoStop=bool(stop_rule and stop_rule.stop_before))

        progress()
        _go_top(main, 0.3)
        _park_mouse(main)

        previous_fp = None
        prefix = _file_prefix()
        streak = FailureStreak()
        try:
            started = time.monotonic()
            while (limit is None or result.rows < limit) and (max_seconds is None or time.monotonic() - started < max_seconds):
                if control.should_stop():
                    result.aborted = STOP_REASON
                    break
                sel = _read_selection(main)
                if sel.band is None and result.rows:
                    sel = _step_past_blank(main, log, control.debug, result.rows)
                if sel.band is None:
                    sel = _find_selection_again(main)
                if sel is None:
                    raise UiError(f"목록 {result.rows}번째 방에서 선택 표시를 찾지 못함")
                if sel.fp == previous_fp:
                    sel = _recheck_end(main, previous_fp)
                    if sel is None:
                        result.finished = True
                        break
                previous_fp = sel.fp
                result.rows += 1

                if _is_unread(sel.img, sel.band):
                    result.skipped_unread += 1
                else:
                    target = inbox / f"{prefix}_{result.rows:05d}.txt"
                    ok, title, note = _export_selected(main, target)
                    _park_mouse(main)
                    abort = streak.update(ok)
                    if ok:
                        result.exported.append(target)  # 순서가 바뀌어 다시 만난 방은 처리 단계에서 합친다
                        if stop_rule and stop_rule.observe(result.rows, newest_message_time_of_file(target)):
                            result.stopped_by_rule = True
                            progress()  # 마지막 행도 진행 기록에 넣고 끝낸다
                            break
                    else:
                        result.record_failure(title, note, f"목록 {result.rows}번째 방", log)
                        if abort:  # 포커스를 잃은 채 키를 계속 누르지 않도록 멈춘다
                            result.aborted = abort
                            progress()
                            break
                progress()
                if result.rows % 25 == 0:
                    log(f"  진행 중: 방 {result.rows}개 확인 (내보냄 {len(result.exported)})")
                keyboard.send_keys("{DOWN}")
                time.sleep(0.25)
        except Exception as exc:  # 도중에 화면을 잃었다. 그때까지의 결과를 돌려줘 저장할지 고를 수 있게 한다
            result.aborted = _abort_walk(main, exc, log, control.debug)
        finally:
            try:
                _go_top(main, 0)  # 다음 실행이 끝에서 시작하지 않게 맨 위로 돌린다
            except Exception:
                pass
        return result


def read_unread_and_export(inbox: Path, log=print, max_seconds: float | None = None, max_rooms: int = 1000,
                           control: RunControl | None = None) -> UnreadResult:
    """안읽음 탭의 방을 위에서부터 하나씩 열어(읽음 처리됨) 내보낸다. 탭이 빌 때까지 반복하고, 비었다고 본 뒤에도
    잠시 기다려 새 대화가 오면 다시 위에서부터 처리한다. 사용자가 읽기를 승인했을 때만 호출한다."""
    control = control or RunControl()
    with _kakaotalk_window(inbox, log) as main:
        _prepare_list(main, log, control.debug)
        result = UnreadResult()
        control.stage("unread", attempts=0, exported=0, failures=0)
        _set_filter(main, "unread")
        streak, started, prefix = FailureStreak(), time.monotonic(), _file_prefix()
        try:
            while len(result.exported) + result.failures < max_rooms:
                if max_seconds is not None and time.monotonic() - started >= max_seconds:
                    result.aborted = TIME_LIMIT_REASON
                    break
                if control.should_stop():
                    result.aborted = STOP_REASON
                    break
                _go_top(main)
                _park_mouse(main)
                if _read_selection(main).band is None:  # 비었다. 그 사이 새 대화가 왔는지 한 번 더 본다
                    time.sleep(5)
                    _go_top(main)
                    if _read_selection(main).band is None:
                        result.emptied = True
                        break
                result.rounds += 1
                target = inbox / f"{prefix}_unread_{len(result.exported) + result.failures:05d}.txt"
                ok, title, note = _export_selected(main, target)
                abort = streak.update(ok)
                if ok:
                    result.exported.append(target)
                else:
                    result.record_failure(title, note, f"안읽음 {result.rounds}번째 시도", log)
                control.stage("unread", attempts=result.rounds, exported=len(result.exported), failures=result.failures)
                if abort:
                    result.aborted = abort
                    break
                if len(result.exported) % 10 == 0 and result.exported:
                    log(f"  진행 중: 안읽음 {len(result.exported)}개 내보냄")
        except Exception as exc:
            result.aborted = _abort_walk(main, exc, log, control.debug)
        finally:
            try:
                _set_filter(main, "all")
            except Exception:
                pass
        return result


# --- 이름 검색 -------------------------------------------------------------------------------
# 확인한 범위는 docs/verification.md(A5), 화면에서 알게 된 사실은 docs/findings.md.
# 입력칸이나 결과 목록을 가려내지 못하면 방을 열지 않고 멈춘다.

CLICK_SEARCH_OPEN = (BASE_WIDTH - 111, 55)  # 오른쪽 위 검색 아이콘(토글)
BOX_SEARCH_RESULTS = (60, 150, 300, 300)  # 결과가 없으면 비어 있는 자리
SEARCH_MAX_ROWS = 300


@dataclass
class SearchResult(ExportResult):
    skipped_unread: int = 0


def _search_list(main):
    """검색 결과 목록. 보이는 목록이 하나가 아니면 어느 것인지 알 수 없으므로 멈춘다."""
    lists = [c for c in main.descendants(class_name=LIST_CLASS) if c.is_visible()]
    if len(lists) != 1:
        raise UiError(f"검색 결과 목록을 가려내지 못함(보이는 목록 {len(lists)}개)")
    return lists[0]


def _focus_search_list(main) -> None:
    _search_list(main).set_focus()


def _open_search(main, name: str) -> None:
    """검색창을 열어 name을 넣는다. 키를 치지 않고 입력칸의 값을 바꾼다(다른 창에 입력되지 않게)."""
    _click(main, CLICK_SEARCH_OPEN)
    edit = next((c for c in main.descendants(class_name="Edit") if c.is_visible()), None)
    if edit is None:
        raise UiError("검색창을 찾지 못함")
    edit.set_edit_text(name)
    time.sleep(1.5)
    if edit.get_value() != name or _dark_fraction(_capture(main), BOX_SEARCH_TEXT) <= 0.03:
        raise UiError("검색어가 검색창에 들어가지 않음")


def search_and_export(inbox: Path, name: str, read_unread: bool, log=print, max_seconds: float | None = None,
                      control: RunControl | None = None) -> SearchResult:
    """채팅 목록에서 name을 검색해 나온 방을 차례로 내보낸다. 안읽은 방은 read_unread일 때만 연다."""
    control = control or RunControl()
    with _kakaotalk_window(inbox, log) as main:
        _prepare_list(main, log, control.debug)
        result = SearchResult()
        streak, started, prefix, previous_fp = FailureStreak(), time.monotonic(), _file_prefix(), None
        try:
            _open_search(main, name)
            _focus_search_list(main)
            keyboard.send_keys("{HOME}")
            time.sleep(0.6)
            _park_mouse(main)
            sel = _read_selection(main)
            if sel.band is None and _dark_fraction(sel.img, BOX_SEARCH_RESULTS) < 0.005:
                return result  # 결과 없음
            for row in range(1, SEARCH_MAX_ROWS + 1):
                if control.should_stop():
                    result.aborted = STOP_REASON
                    break
                if max_seconds is not None and time.monotonic() - started >= max_seconds:
                    result.aborted = TIME_LIMIT_REASON
                    break
                if sel.band is None:
                    raise UiError(f"검색 결과 {row}번째에서 선택 표시를 찾지 못함")
                if sel.fp == previous_fp:
                    break  # 끝
                previous_fp = sel.fp
                if _is_unread(sel.img, sel.band) and not read_unread:
                    result.skipped_unread += 1
                else:
                    target = inbox / f"{prefix}_search_{row:05d}_{hashlib.md5(name.encode()).hexdigest()[:6]}.txt"
                    ok, title, note = _export_selected(main, target, _focus_search_list)
                    _park_mouse(main)
                    abort = streak.update(ok)
                    if ok:
                        result.exported.append(target)
                    else:
                        result.record_failure(title, note, f"'{name}' 검색 {row}번째 방", log)
                        if abort:
                            result.aborted = abort
                            break
                _focus_search_list(main)
                keyboard.send_keys("{DOWN}")
                time.sleep(0.4)
                sel = _read_selection(main)
            else:
                result.aborted = f"검색 결과가 {SEARCH_MAX_ROWS}개를 넘음"
        except Exception as exc:  # 화면을 잃어도 그때까지의 결과는 돌려준다
            result.aborted = _abort_walk(main, exc, log, control.debug)
        finally:
            try:
                _click(main, CLICK_SEARCH_CLOSE)
                _go_top(main, 0)
            except Exception:
                pass
        return result
