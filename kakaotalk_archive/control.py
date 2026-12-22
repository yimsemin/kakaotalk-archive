"""실행 중인 작업의 진행 상황 기록(archive/progress.json)과 멈춤 신호.

멈춤 신호는 두 가지다: 대시보드의 [멈추기] 버튼이 만드는 파일(archive/_stop)과 키보드의 멈춤 키(STOP_KEY).
작업은 방 하나를 마칠 때마다 should_stop()을 확인해, 처리 중이던 방까지 마치고 멈춘다.
archive가 없는 RunControl()은 아무것도 쓰지 않고 멈추지도 않는다(제어가 필요 없는 호출용).
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

from .clock import now_iso
from .jsonio import write_json

STOP_KEY = "F9"
LOGIN_CODE = "kakaotalk_login"  # 진행 기록 outcome.code: 카카오톡 메인 창이 없어(로그인 필요) 내보내지 못했다
_STOP_VK = 0x78  # F9. 순회가 보내는 키(방향키·Home·Ctrl+S 등)와 겹치지 않는다
STOP_REASON = "사용자가 멈춤"
TIME_LIMIT_REASON = "시간 제한에 도달"
PROGRESS_FILE = "progress.json"
STOP_FILE = "_stop"


def _key_is_down() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    return bool(ctypes.windll.user32.GetAsyncKeyState(_STOP_VK) & 0x8000)


class RunControl:
    def __init__(self, archive: Path | None = None, command: str = "", poll_key: bool = True, debug: bool = False) -> None:
        self.archive = archive
        self.debug = debug  # 실패한 화면을 이미지로 남기는가
        self.stopped = False  # 멈춤 신호를 받았는가
        self._key_hit = threading.Event()
        self._done = threading.Event()
        self._data: dict = {}
        if archive is None:
            return
        (archive / STOP_FILE).unlink(missing_ok=True)  # 지난 실행이 남긴 신호로 바로 멈추지 않게 한다
        self._data = {"command": command, "state": "running", "phase": "", "startedAt": now_iso(), "stopKey": STOP_KEY, "stopped": False}
        self._write()
        if poll_key and sys.platform == "win32":
            threading.Thread(target=self._watch_key, daemon=True).start()

    def _watch_key(self) -> None:
        while not self._done.wait(0.05):  # 키를 잠깐 눌러도 놓치지 않도록 짧은 간격으로 지켜본다
            if _key_is_down():
                self._key_hit.set()

    def _write(self) -> None:
        self._data["updatedAt"] = now_iso()
        try:
            write_json(self.archive / PROGRESS_FILE, self._data)
        except OSError:  # 대시보드가 같은 순간에 파일을 읽고 있으면 바꿔치기가 실패할 수 있다. 진행 기록은 다음 갱신에 다시 쓴다
            pass

    def update(self, phase: str | None = None, **fields) -> None:
        if self.archive is None:
            return
        if phase is not None:
            self._data["phase"] = phase
        self._data.update(fields)
        self._write()

    def stage(self, name: str, **fields) -> None:
        """지금 단계(name: walk/unread)와 그 단계의 진행 수치를 기록한다. 단계마다 칸이 따로라 서로 덮어쓰지 않는다."""
        if self.archive is None:
            return
        self._data["phase"] = name
        self._data.setdefault("phases", {}).setdefault(name, {}).update(fields)
        self._write()

    def should_stop(self) -> bool:
        if self.archive is None:
            return False
        if not self.stopped and (self._key_hit.is_set() or (self.archive / STOP_FILE).exists()):
            self.stopped = True
            self.update(stopped=True)
        return self.stopped

    def finish(self, exit_code: int, outcome: tuple[str, str] | None = None, error_code: str = "") -> None:
        """outcome: (종류 ok/stopped/limit/aborted, 사용자에게 보일 결과 문장)."""
        if self.archive is None:
            return
        self._done.set()
        (self.archive / STOP_FILE).unlink(missing_ok=True)
        self.update(state="finished", exitCode=exit_code, **({"outcome": {"kind": outcome[0], "text": outcome[1], **({"code": error_code} if error_code else {})}} if outcome else {}))


def request_stop(archive: Path) -> None:
    """대시보드가 실행 중인 작업에 멈춤을 요청한다."""
    (archive / STOP_FILE).write_text("", encoding="utf-8")


def clear_signals(archive: Path) -> None:
    """작업을 시작하기 전에 지난 실행의 멈춤 신호·진행 기록을 지운다."""
    for name in (STOP_FILE, PROGRESS_FILE):
        (archive / name).unlink(missing_ok=True)

