"""진행 중인 작업의 기록(archive/job.json)과 작업 로그(archive/job.log). `refresh`가 쓰고 `status --json`이 읽는다.

로그에는 단계 진행과 결과만 남긴다(암호·인증 정보·메시지 본문은 쓰지 않는다).
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

from .clock import now_iso
from .jsonio import write_json

JOB_FILE = "job.json"
LOG_FILE = "job.log"
TOUCH_EVERY = 5  # 로그가 잦아도 job.json은 이 간격(초)으로만 갱신한다


class JobRecorder:
    """한 작업의 진행 기록. 기록 파일을 쓸 수 없어도 작업은 멈추지 않는다."""

    def __init__(self, archive: Path, kind: str, echo=print) -> None:
        self.archive, self.echo = archive, echo
        self._last_touch = 0.0
        self.data: dict = {"id": f"{kind}-{datetime.now():%Y%m%d-%H%M%S}", "kind": kind, "state": "running", "stage": "", "stage_label": "", "active_stages": [],
                           "stage_index": 0, "stage_total": 0, "done": None, "total": None, "unit": None, "started_at": now_iso(),
                           "updated_at": now_iso(), "message": "", "waiting": [], "exit_code": None}

    def start(self, **fields) -> None:
        self.archive.mkdir(parents=True, exist_ok=True)
        try:
            (self.archive / LOG_FILE).write_text("", encoding="utf-8")  # 마지막 실행의 기록만 남긴다
        except OSError:
            pass
        self.update(**fields)

    def update(self, **fields) -> None:
        self.data.update(fields)
        self.data["updated_at"] = now_iso()
        self._last_touch = time.monotonic()
        try:
            write_json(self.archive / JOB_FILE, self.data)
        except OSError:
            pass

    def stage(self, name: str, label: str, index: int, total: int) -> None:
        self.set_stages([(name, label)], index, total)

    def set_stages(self, active: list[tuple[str, str]], index: int, total: int) -> None:
        """지금 실행 중인 단계(동시에 둘일 수 있다). stage·stage_label은 그 가운데 첫째, active_stages는 모두."""
        self.log(f"단계 {index}/{total}: {' · '.join(label for _, label in active)}")
        self.update(stage=active[0][0], stage_label=" · ".join(label for _, label in active), active_stages=[n for n, _ in active],
                    stage_index=index, stage_total=total, done=None, total=None, unit=None)

    def stage_done(self, name: str, labels: dict[str, str]) -> None:
        """동시에 도는 단계 가운데 하나가 끝났다. 남은 단계로 stage를 넘긴다."""
        left = [n for n in self.data["active_stages"] if n != name]
        self.update(active_stages=left, stage=left[0] if left else self.data["stage"], stage_label=" · ".join(labels[n] for n in left) if left else self.data["stage_label"])

    def progress(self, done: int | None, total: int | None, unit: str | None) -> None:
        self.update(done=done, total=total, unit=unit)

    def wait(self, code: str, kind: str, message: str) -> None:
        """사용자의 행동을 기다리기 시작한다(kind: login | enter | password | approve | other). 동시에 여럿을 기다릴 수 있다."""
        self.log(f"사용자 확인 필요: {message}")
        waiting = [w for w in self.data["waiting"] if w["code"] != code] + [{"code": code, "kind": kind, "message": message, "since": now_iso()}]
        self.update(state="waiting_user", waiting=waiting)

    def clear_wait(self, code: str | None = None) -> None:
        waiting = [w for w in self.data["waiting"] if code is not None and w["code"] != code]
        if waiting != self.data["waiting"]:
            self.update(state="waiting_user" if waiting else "running", waiting=waiting)

    def log(self, text: str) -> None:
        line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {text}"
        try:
            with open(self.archive / LOG_FILE, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass
        self.echo(line)
        if time.monotonic() - self._last_touch >= TOUCH_EVERY:
            self.update()

    def finish(self, state: str, exit_code: int, message: str) -> None:
        """state: finished | failed | stopped."""
        self.log(message)
        self.update(state=state, exit_code=exit_code, message=message, waiting=[])
