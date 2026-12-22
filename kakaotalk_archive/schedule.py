"""예약 실행: 대시보드가 켜져 있는 동안, 정한 시각에 PC를 쓰지 않으면 대화 내보내기를 시작한다.

따로 상주하는 프로그램은 없다. 정한 시각부터 WINDOW 안에 키보드·마우스 입력이 IDLE_SECONDS 동안 없고 화면이 잠겨 있지 않을 때 시작하고,
그때까지 조건이 맞지 않으면 그날은 건너뛴다. 화면에서 예약을 저장한 시각 이전의 것은 실행하지 않는다.
"""
from __future__ import annotations

import sys
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Callable

from .jsonio import read_json, write_json

STATE_FILE = "schedule_state.json"  # 마지막으로 처리한 예약 시각과 결과(logs/에 둔다)
WINDOW = timedelta(hours=2)
IDLE_SECONDS = 600
STARTED, MISSED, FAILED = "started", "missed", "failed"


def latest_slot(now: datetime, at: str) -> datetime:
    """now까지 지난 가장 최근의 예약 시각. at은 "HH:MM"."""
    slot = datetime.combine(now.date(), time.fromisoformat(at))
    return slot if slot <= now else slot - timedelta(days=1)


def idle_seconds() -> float:
    """이 Windows 세션에서 마지막 키보드·마우스 입력 뒤 지난 시간. 알 수 없으면 0(쓰는 중으로 본다)."""
    if sys.platform != "win32":
        return 0
    import ctypes
    from ctypes import wintypes

    class LastInput(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    info = LastInput(ctypes.sizeof(LastInput), 0)
    if not ctypes.WinDLL("user32").GetLastInputInfo(ctypes.byref(info)):
        return 0
    return ((ctypes.WinDLL("kernel32").GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000


def screen_locked() -> bool:
    """화면이 잠겨 있으면 입력 데스크톱을 열 수 없다(카카오톡을 조작할 수 없다)."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    handle = user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
    if not handle:
        return True
    user32.CloseDesktop(handle)
    return False


class Scheduler:
    def __init__(self, state_dir: Path) -> None:
        self.state_file = state_dir / STATE_FILE
        self.waiting = ""  # 예약 시각이 지났는데 아직 시작하지 않은 이유
        self.idle, self.locked = idle_seconds, screen_locked

    def state(self) -> dict:
        try:
            return read_json(self.state_file)
        except (OSError, ValueError):
            return {}

    def _record(self, slot: datetime, result: str, now: datetime, message: str = "") -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        write_json(self.state_file, {"slot": slot.isoformat(), "result": result, "at": now.isoformat(timespec="seconds"), "message": message})

    def skip_past(self, at: str, now: datetime) -> None:
        """예약을 저장할 때: 이미 지난 시각으로는 바로 시작하지 않는다."""
        self.waiting = ""
        if at:
            self._record(latest_slot(now, at), "", now)

    def next_run(self, at: str, now: datetime) -> datetime:
        slot = latest_slot(now, at)
        due = self.state().get("slot") != slot.isoformat() and now - slot <= WINDOW
        return slot if due else slot + timedelta(days=1)

    def tick(self, at: str, now: datetime, busy: bool, start: Callable[[], None]) -> None:
        """start는 내보내기를 시작하고, 시작할 수 없으면 사용자에게 보일 문구를 담은 예외를 낸다."""
        self.waiting = ""
        if not at:
            return
        slot = latest_slot(now, at)
        if self.state().get("slot") == slot.isoformat():
            return
        if now - slot > WINDOW:
            self._record(slot, MISSED, now, "PC를 쓰는 중이거나 화면이 잠겨 있었거나, 대시보드가 꺼져 있었습니다.")
        elif busy:
            self.waiting = "실행 중인 작업이 끝나기를 기다립니다."
        elif self.locked():
            self.waiting = "화면 잠금이 풀리기를 기다립니다."
        elif self.idle() < IDLE_SECONDS:
            self.waiting = f"키보드·마우스를 {IDLE_SECONDS // 60}분 동안 쓰지 않으면 시작합니다."
        else:
            try:
                start()
            except (OSError, ValueError, RuntimeError) as exc:
                self._record(slot, FAILED, now, str(exc))
            else:
                self._record(slot, STARTED, now)
