"""카카오톡 PC 목록 순회와 대화 내보내기(UI 자동화). 규칙은 docs/findings.md.

입력은 저장 대화상자의 파일 이름 칸에만 한다. 대화방 입력창에는 입력하지 않는다.
안읽음 방은 열지 않는다(열면 읽음 처리된다).
"""
from __future__ import annotations

import ctypes
import hashlib
import time
from dataclasses import dataclass, field
from pathlib import Path

from pywinauto import Desktop, keyboard, mouse

from .parser import newest_message_time_of_file
from .walk_policy import FAILURE_LIMIT, StopRule

WM_CLOSE = 0x0010
ROOM_CLASS = "EVA_Window_Dblclk"
LIST_CLASS = "EVA_VH_ListControl_Dblclk"


class UiError(RuntimeError):
    """UI가 예상과 달라 안전하게 이어갈 수 없을 때."""


@dataclass
class WalkResult:
    rows: int = 0
    skipped_unread: int = 0
    export_failures: list[str] = field(default_factory=list)  # 방 제목 또는 행 번호
    exported: list[Path] = field(default_factory=list)
    finished: bool = False  # 목록 끝까지 갔는가
    stopped_by_rule: bool = False  # 지난번 기준 시각 이전의 방이 연달아 나와 멈췄는가
    aborted: str = ""  # 연속 실패 등으로 중단한 이유


def _main_window():
    wins = [w for w in Desktop(backend="uia").windows(class_name=ROOM_CLASS) if w.is_visible() and w.window_text() == "카카오톡"]
    if not wins:
        raise UiError("카카오톡 메인 창을 찾지 못함 (로그인·창 표시 상태를 확인)")
    return wins[0]


def _selected_band(img):
    """목록 오른쪽 가장자리 열에서 선택 행의 회색 띠 (위, 아래) y."""
    px = img.convert("RGB").load()
    x = img.size[0] - 20  # 목록 오른쪽 가장자리(스크롤바 안쪽). 창 너비는 사용자가 바꾼다
    ys = [y for y in range(110, min(img.size[1], 800)) if all(abs(px[x, y][c] - 235) <= 6 for c in range(3))]
    if not ys:
        return None
    end = ys[0]
    for y in ys[1:]:  # 첫 연속 구간만 선택 띠로 본다(글자 사이 2px 틈은 허용)
        if y - end > 3:
            break
        end = y
    return ys[0], end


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


def _click(main, dx: int, dy: int) -> None:
    r = main.rectangle()
    mouse.click(coords=(r.left + dx, r.top + dy))  # 창 모서리 기준 고정 오프셋(DPI 96)
    time.sleep(0.8)


def ensure_all_tab(main) -> None:
    """카카오톡을 '채팅' 탭의 '전체' 목록으로 맞춘다. 맞추지 못하면 UiError."""
    main.set_focus()
    time.sleep(0.5)
    _click(main, 32, 117)  # 왼쪽 칼럼의 채팅 아이콘(이미 채팅 탭이어도 무해)
    img = main.capture_as_image()
    if _dark_fraction(img, (354, 95, 370, 111)) > 0.03:  # 검색어가 입력된 검색창(필터 줄이 사라진 상태): 오른쪽 X로 닫는다
        _click(main, 362, 103)
        img = main.capture_as_image()
    if _dark_fraction(img, (100, 137, 132, 165)) > 0.5 and _dark_fraction(img, (100, 82, 132, 108)) < 0.3:
        _click(main, 362, 103)  # 검색창이 열려 있으면 레이아웃이 아래로 밀려 좌표가 어긋난다: 오른쪽의 X로 닫는다
        img = main.capture_as_image()
    if _dark_fraction(img, (86, 48, 120, 68)) < 0.1 or _dark_fraction(img, (152, 48, 222, 68)) > 0.05:
        _click(main, 87, 57)  # 상단의 '채팅'(오픈채팅 탭이 선택된 경우)
        img = main.capture_as_image()
    if _dark_fraction(img, (100, 82, 132, 108)) < 0.5:
        _click(main, 115, 95)  # '전체' 필터
        img = main.capture_as_image()
    if _dark_fraction(img, (86, 48, 120, 68)) < 0.1 or _dark_fraction(img, (100, 82, 132, 108)) < 0.5:
        raise UiError("'채팅 - 전체' 탭으로 맞추지 못함 (창 크기·배율이 기준과 다름)")


def _focus_list(main) -> None:
    try:
        main.descendants(class_name=LIST_CLASS)[0].set_focus()
    except Exception as exc:  # 포커스를 못 잡으면 키 입력이 엉뚱한 곳으로 가므로 중단한다
        raise UiError(f"방 목록에 포커스를 두지 못함: {exc}") from exc


def _wait(predicate, timeout: float, step: float = 0.2):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if (value := predicate()):
            return value
        time.sleep(step)
    return None


def _open_selected(main):
    before = {w.handle for w in Desktop(backend="uia").windows(class_name=ROOM_CLASS)}
    keyboard.send_keys("{ENTER}")

    def new_room():
        for w in Desktop(backend="uia").windows(class_name=ROOM_CLASS):
            if w.handle not in before and w.is_visible() and w.window_text():
                return w
        return None

    return _wait(new_room, 4.0)


def _export(room, target: Path) -> tuple[bool, bool]:
    """방 창에서 Ctrl+S로 대화를 target에 저장한다. (저장됨, 저장 대화상자를 봤는지)를 돌려준다.
    대화상자를 못 본 경우에만 다시 시도해야 한다(저장이 이미 시작됐으면 Ctrl+S를 또 누르면 안 된다)."""
    room.set_focus()
    time.sleep(0.4)
    keyboard.send_keys("^s")
    dialog = _wait(lambda: next(iter(Desktop(backend="win32").windows(title="다른 이름으로 저장")), None), 4.0)
    if dialog is None:
        return False, False
    time.sleep(0.8)  # 대화상자 입력칸이 준비되기 전에 치면 첫 글자가 빠져 경로 오류가 난다
    keyboard.send_keys("^a")
    keyboard.send_keys(str(target.resolve()), pause=0.02, with_spaces=True)
    keyboard.send_keys("{ENTER}")

    def stable():
        if not target.exists():
            return False
        size = target.stat().st_size
        time.sleep(1.0)
        return size > 0 and size == target.stat().st_size

    return bool(_wait(stable, 90.0, 0.5)), True  # 큰 방은 저장에 오래 걸린다


def _recover(main) -> None:
    """남은 저장 대화상자·방 창을 닫고 목록에 포커스를 되돌린다(열기·저장이 실패한 뒤 키 입력이 엉뚱한 곳으로 가지 않게)."""
    for dialog in Desktop(backend="win32").windows(title="다른 이름으로 저장"):
        ctypes.windll.user32.PostMessageW(dialog.handle, WM_CLOSE, 0, 0)
    for win in Desktop(backend="uia").windows(class_name=ROOM_CLASS):
        if win.handle != main.handle and win.is_visible():
            ctypes.windll.user32.PostMessageW(win.handle, WM_CLOSE, 0, 0)
    time.sleep(0.6)
    main.set_focus()
    _focus_list(main)


def _close(room) -> None:
    ctypes.windll.user32.PostMessageW(room.handle, WM_CLOSE, 0, 0)  # 완료 팝업이 있으면 close()가 실패한다
    if not _wait(lambda: not ctypes.windll.user32.IsWindow(room.handle), 5.0):
        raise UiError("방 창을 닫지 못함 (완료 팝업이 남았을 수 있음)")


def _export_selected(main, target: Path) -> tuple[bool, str]:
    """선택된 행의 방을 열어 target으로 내보내고 닫는다. (저장됨, 방 제목)을 돌려준다."""
    room = _open_selected(main) or _open_selected(main)  # 일시적으로 안 열리면 한 번 더
    if room is None:
        _recover(main)
        return False, ""
    title = room.window_text()
    return _save_and_close(main, room, target), title


def _save_and_close(main, room, target: Path) -> bool:
    ok, seen = _export(room, target)
    if not ok and not seen:
        ok, seen = _export(room, target)  # 저장 대화상자가 안 뜬 경우에만 한 번 더
    if not ok:
        _recover(main)
    _close(room)
    _focus_list(main)
    return ok


def _open_matching(main, title: str, max_results: int = 8):
    """검색 결과를 위에서부터 열어 보며 방 제목이 title과 정확히 같은 방을 찾아 연 채로 돌려준다. 없으면 None.
    사람 이름으로 검색하면 그 사람이 든 여러 방이 나오므로 첫 결과를 믿지 않는다(다른 방은 읽음 처리만 되고 저장하지 않는다)."""
    previous = None
    for _ in range(max_results):
        img = main.capture_as_image()
        band = _selected_band(img)
        if band is None:
            return None
        fp = hashlib.md5(img.crop((66, band[0], img.size[0] - 5, band[1] + 1)).tobytes()).hexdigest()
        if fp == previous:  # 선택이 더 내려가지 않는다: 결과의 끝
            return None
        previous = fp
        room = _open_selected(main) or _open_selected(main)
        if room is None:
            _recover(main)
            return None
        if room.window_text() == title:
            return room
        _close(room)
        _focus_list(main)
        keyboard.send_keys("{DOWN}")
        time.sleep(0.4)
    return None


def walk_and_export(inbox: Path, limit: int | None = None, log=print, max_seconds: float | None = None,
                    stop_rule: StopRule | None = None) -> WalkResult:
    """'전체' 탭 목록을 Home부터 한 행씩 내려가며 안읽음이 아닌 방을 inbox/<번호>.txt로 내보낸다.
    stop_rule이 있으면 내보낸 방의 가장 최근 메시지 시각으로 어디서 멈출지 판단한다(없으면 끝까지)."""
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    inbox.mkdir(parents=True, exist_ok=True)
    main = _main_window()
    ensure_all_tab(main)
    result = WalkResult()
    _focus_list(main)
    keyboard.send_keys("{HOME}")
    time.sleep(0.3)
    left, top = main.rectangle().left, main.rectangle().top
    mouse.move(coords=(left + 30, top + 700))  # 호버 띠가 생기지 않게 목록 밖으로 치운다

    previous_fp = None
    failures = 0  # 연속 실패 수
    try:
        started = time.monotonic()
        while (limit is None or result.rows < limit) and (max_seconds is None or time.monotonic() - started < max_seconds):
            img = main.capture_as_image()
            band = _selected_band(img)
            if band is None:
                raise UiError(f"{result.rows}번째 행에서 선택 띠를 찾지 못함")
            fp = hashlib.md5(img.crop((66, band[0], img.size[0] - 5, band[1] + 1)).tobytes()).hexdigest()
            if fp == previous_fp:  # 선택이 안 움직였다: 진짜 끝이거나 포커스를 잃은 것
                for _ in range(3):
                    _recover(main)
                    keyboard.send_keys("{DOWN}")
                    time.sleep(0.6)
                    img = main.capture_as_image()
                    band = _selected_band(img)
                    if band is not None:
                        fp = hashlib.md5(img.crop((66, band[0], img.size[0] - 5, band[1] + 1)).tobytes()).hexdigest()
                        if fp != previous_fp:
                            break
                if band is None or fp == previous_fp:
                    result.finished = True
                    break
            previous_fp = fp
            result.rows += 1

            if _is_unread(img, band):
                result.skipped_unread += 1
            else:
                target = inbox / f"{result.rows:05d}.txt"
                ok, title = _export_selected(main, target)
                mouse.move(coords=(left + 30, top + 700))
                if ok:
                    failures = 0
                    result.exported.append(target)  # 순서가 바뀌어 다시 만난 방은 처리 단계에서 합친다
                    if stop_rule and stop_rule.observe(result.rows, newest_message_time_of_file(target)):
                        result.stopped_by_rule = True
                        break
                else:
                    failures += 1
                    result.export_failures.append(title or f"행 {result.rows}")
                    if failures >= FAILURE_LIMIT:  # 포커스를 잃은 채 키를 계속 누르지 않도록 멈춘다
                        result.aborted = f"방 열기·저장이 연속 {FAILURE_LIMIT}번 실패해 중단"
                        break
            if result.rows % 25 == 0:
                log(f"  {result.rows}행 처리 (내보냄 {len(result.exported)})")
            keyboard.send_keys("{DOWN}")
            time.sleep(0.25)
    finally:
        try:
            _focus_list(main)
            keyboard.send_keys("{HOME}")  # 다음 실행이 끝에서 시작하지 않게 맨 위로 돌린다
        except UiError:
            pass
    return result


@dataclass
class UnreadResult:
    exported: list[Path] = field(default_factory=list)
    export_failures: list[str] = field(default_factory=list)
    rounds: int = 0  # 안읽음 탭을 위에서부터 처리한 횟수(그 사이 새 대화가 오면 다시 한다)
    emptied: bool = False  # 안읽음 탭이 비었는가
    aborted: str = ""


def _set_filter(main, which: str) -> None:
    """'전체' 또는 '안읽음' 필터로 바꾼다. 맞추지 못하면 UiError."""
    box = {"all": (100, 82, 132, 108), "unread": (146, 82, 176, 108)}[which]
    click = {"all": (115, 95), "unread": (160, 95)}[which]
    if _dark_fraction(main.capture_as_image(), box) < 0.5:
        _click(main, *click)
    if _dark_fraction(main.capture_as_image(), box) < 0.5:
        raise UiError(f"'{'전체' if which == 'all' else '안읽음'}' 필터로 바꾸지 못함")


def read_unread_and_export(inbox: Path, log=print, max_seconds: float | None = None, max_rooms: int = 1000) -> UnreadResult:
    """안읽음 탭의 방을 위에서부터 하나씩 열어(읽음 처리됨) 내보낸다. 탭이 빌 때까지 반복하고, 비었다고 본 뒤에도
    잠시 기다려 새 대화가 오면 다시 위에서부터 처리한다. 사용자가 읽기를 승인했을 때만 호출한다."""
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    inbox.mkdir(parents=True, exist_ok=True)
    main = _main_window()
    ensure_all_tab(main)
    result = UnreadResult()
    _set_filter(main, "unread")
    failures, started = 0, time.monotonic()
    left, top = main.rectangle().left, main.rectangle().top
    try:
        while len(result.exported) + len(result.export_failures) < max_rooms:
            if max_seconds is not None and time.monotonic() - started >= max_seconds:
                result.aborted = "시간 제한에 도달"
                break
            _focus_list(main)
            keyboard.send_keys("{HOME}")
            time.sleep(0.6)
            mouse.move(coords=(left + 30, top + 700))
            if _selected_band(main.capture_as_image()) is None:  # 비었다. 그 사이 새 대화가 왔는지 한 번 더 본다
                time.sleep(5)
                _focus_list(main)
                keyboard.send_keys("{HOME}")
                time.sleep(0.6)
                if _selected_band(main.capture_as_image()) is None:
                    result.emptied = True
                    break
            result.rounds += 1
            target = inbox / f"unread_{len(result.exported) + len(result.export_failures):05d}.txt"
            ok, title = _export_selected(main, target)
            if ok:
                failures = 0
                result.exported.append(target)
            else:
                failures += 1
                result.export_failures.append(title or "(열리지 않음)")
                if failures >= FAILURE_LIMIT:
                    result.aborted = f"방 열기·저장이 연속 {FAILURE_LIMIT}번 실패해 중단"
                    break
            if len(result.exported) % 10 == 0 and result.exported:
                log(f"  안읽음 {len(result.exported)}개 처리")
    finally:
        try:
            _set_filter(main, "all")
        except UiError:
            pass
    return result


@dataclass
class RetryResult:
    exported: list[Path] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)  # 검색 결과가 없거나 다른 방이 열린 방
    failed: list[str] = field(default_factory=list)  # 열었지만 저장하지 못한 방
    aborted: str = ""


def _escape_keys(text: str) -> str:
    return "".join("{" + c + "}" if c in "{}()+^%~" else c for c in text)


def retry_and_export(inbox: Path, titles: list[str], log=print) -> RetryResult:
    """방 이름을 검색창에 입력하고 결과 중 제목이 정확히 같은 방을 열어 내보낸다(방을 하나씩 다시 찾는 용도).
    그런 방이 없으면 저장하지 않고 '못 찾음'으로 남긴다. 사용자가 읽기를 승인했을 때만 호출한다."""
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    inbox.mkdir(parents=True, exist_ok=True)
    main = _main_window()
    result = RetryResult()
    failures = 0
    for i, title in enumerate(titles, 1):
        ensure_all_tab(main)  # 열려 있는 검색창도 닫는다
        _click(main, 281, 55)  # 검색 아이콘(오른쪽 위 모서리 기준 고정 오프셋)
        keyboard.send_keys(_escape_keys(title), with_spaces=True, pause=0.05)
        time.sleep(1.5)
        if _selected_band(main.capture_as_image()) is None:
            result.not_found.append(title)
            continue
        room = _open_matching(main, title)
        if room is None:
            result.not_found.append(title)
            continue
        target = inbox / f"retry_{i:05d}.txt"
        if _save_and_close(main, room, target):
            failures = 0
            result.exported.append(target)
        else:
            failures += 1
            result.failed.append(title)
            if failures >= FAILURE_LIMIT:
                result.aborted = f"방 열기·저장이 연속 {FAILURE_LIMIT}번 실패해 중단"
                break
        if i % 10 == 0:
            log(f"  재시도 {i}/{len(titles)}")
    try:
        ensure_all_tab(main)
    except UiError:
        pass
    return result
