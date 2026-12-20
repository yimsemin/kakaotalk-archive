"""대시보드의 작업 실행기. 한 번에 작업 하나를 별도 프로세스로 돌리고, 출력과 진행 상황을 화면에 넘긴다.

작업 프로세스는 대시보드와 같은 터미널 창을 공유한다. 창을 닫으면 대시보드와 작업이 함께 끝난다.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from .control import PROGRESS_FILE, clear_signals, request_stop
from .jsonio import read_json

FOLLOWUP_AFTER = (0, 1)  # 본 작업이 이 종료 코드로 끝나야 이어서 실행한다(0 정상, 1 확인할 항목이 있었지만 저장은 됨)
LOG_FILES_KEPT = 30  # logs/에 남겨 두는 실행 로그 파일 수(오래된 것부터 지운다)
LOG_LINES = 400  # 화면에 보여 줄 최근 출력 줄 수


class JobBusy(RuntimeError):
    """이미 다른 작업이 돌고 있을 때."""


def _kill_tree(proc: subprocess.Popen) -> None:
    """작업과 그 아래 프로세스(Chrome 등)를 함께 끝낸다."""
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


class JobRunner:
    def __init__(self, archive: Path, log_dir: Path | None = None) -> None:
        self.archive, self.log_dir = archive, log_dir
        self._logfile = None
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._job: dict | None = None
        self._lines: deque[str] = deque(maxlen=LOG_LINES)

    def start(self, feature_id: str, title: str, argv: list[str], graceful: bool, followup: list[str] | None = None) -> None:
        """argv(실행할 전체 명령)를 새 작업으로 시작한다. followup이 있으면 작업이 정상으로 끝난 뒤(사용자가 멈춘 경우 제외) 이어서 실행한다."""
        with self._lock:
            if self.running():
                raise JobBusy("다른 작업이 실행 중입니다. 끝나거나 멈춘 뒤에 실행하세요.")
            clear_signals(self.archive)
            self._lines.clear()
            self._open_log(feature_id)
            env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"}
            kwargs = {"start_new_session": True} if sys.platform != "win32" else {}
            self._spawn_kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "env": env, **kwargs}
            self._proc = subprocess.Popen(argv, **self._spawn_kwargs)
            self._job = {"feature": feature_id, "title": title, "graceful": graceful, "startedAt": time.time(), "endedAt": None,
                         "stopRequested": False, "forced": False, "exitCode": None,
                         "logFile": f"{self.log_dir.name}/{Path(self._logfile.name).name}" if self._logfile else None}
            threading.Thread(target=self._pump, args=(self._proc, self._job, followup), daemon=True).start()

    def _open_log(self, feature_id: str) -> None:
        """이번 작업의 로그 파일(logs/<시각>_<기능>.log)을 연다. 만들지 못하면 화면 로그만 쓴다. 오래된 파일은 지운다."""
        self._logfile = None
        if self.log_dir is None:
            return
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            self._logfile = open(self.log_dir / f"{datetime.now():%Y%m%d-%H%M%S}_{feature_id}.log", "w", encoding="utf-8")
            for old in sorted(self.log_dir.glob("*_*.log"))[:-LOG_FILES_KEPT]:
                old.unlink(missing_ok=True)
        except OSError:
            self._logfile = None

    def _emit(self, text: str) -> None:
        """로그 한 줄에 시각(시:분:초)을 붙여 화면 로그와 로그 파일에 남긴다."""
        line = f"{datetime.now():%H:%M:%S} {text}" if text else ""
        self._lines.append(line)
        if self._logfile:
            try:
                self._logfile.write(line + "\n")
                self._logfile.flush()
            except OSError:
                pass

    def _drain(self, proc: subprocess.Popen) -> int:
        for raw in proc.stdout:
            self._emit(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
        return proc.wait()

    def _pump(self, proc: subprocess.Popen, job: dict, followup: list[str] | None) -> None:
        code = self._drain(proc)
        if followup and code in FOLLOWUP_AFTER:
            with self._lock:  # 두 프로세스 사이에도 '실행 중'이어야 하므로 endedAt은 아직 두지 않는다
                second = None
                if not job["stopRequested"]:
                    self._emit("")
                    self._emit("--- 이어서 기본 검증을 실행합니다 ---")
                    job["graceful"] = False  # 검증은 바로 끝낼 수 있다
                    second = self._proc = subprocess.Popen(followup, **self._spawn_kwargs)
            if second is not None:
                self._drain(second)  # 작업 결과(exitCode)는 본 작업의 것을 쓴다
        if self._logfile:
            self._logfile.close()
        with self._lock:
            job["exitCode"], job["endedAt"] = code, time.time()

    def forget(self) -> None:
        """끝난 작업의 표시를 지운다(실행 중이면 그대로 둔다)."""
        with self._lock:
            if not self.running():
                self._job = None

    def running(self) -> bool:
        return self._job is not None and self._job["endedAt"] is None

    def stop(self, force: bool = False) -> None:
        """멈춤을 요청한다. 처리 중이던 방까지 마치고 멈추는 작업은 신호만 보내고, force이거나 그런 작업이 아니면 바로 끝낸다."""
        with self._lock:
            if not self.running() or self._job is None:
                return
            self._job["stopRequested"] = True
            if self._job["graceful"] and not force:
                request_stop(self.archive)
                return
            self._job["forced"] = True
            _kill_tree(self._proc)

    def shutdown(self) -> None:
        if self._proc is not None:
            _kill_tree(self._proc)

    def _progress(self) -> dict:
        try:
            return read_json(self.archive / PROGRESS_FILE)
        except (OSError, ValueError):  # 쓰는 도중이거나 깨진 파일이면 이번 갱신은 건너뛴다
            return {}

    def snapshot(self) -> dict | None:
        """화면에 보낼 현재 작업 상태. 작업을 돌린 적이 없으면 None."""
        with self._lock:
            if self._job is None:
                return None
            job, log = dict(self._job), list(self._lines)
        end = job["endedAt"] or time.time()
        job.update(state="done" if job["endedAt"] else "stopping" if job["stopRequested"] else "running",
                   elapsed=int(end - job["startedAt"]), log=log, progress=self._progress())
        return job
