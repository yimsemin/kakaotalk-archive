"""카카오톡 목록 순회의 정책(어디까지 내려갈지). 화면 조작과 분리해 두어 카카오톡 없이 테스트한다.

목록은 최근 메시지 순이다. 지난번에 끝까지 확인한 시각(기준 시각) 이전에 마지막 메시지가 있는 방이 나오면 그 아래는 모두 이미 백업된
방이므로 멈춘다. 전체 백업(--full)은 끝까지, 기간 지정(--since)은 그 날짜까지 내려간다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .clock import now_iso
from .jsonio import read_json, write_json

MARGIN = timedelta(minutes=2)  # 메시지 시각이 분 단위라 기준 시각 근처는 새 메시지로 보고 연다
UNREAD_LOOKBACK = timedelta(days=30)  # 건너뛴 안읽은 방을 찾으려고 기준 시각보다 더 내려가는 한도(계속 안읽은 채 두는 방 때문에 순회가 끝없이 길어지지 않게)
CONSECUTIVE = 3  # 안 바뀐 방이 이만큼 연달아 나와야 멈춘다(한 방의 이상한 시각 하나로 멈추지 않게)
FAILURE_LIMIT = 5  # 열기·저장이 연속으로 이만큼 실패하면 계속하지 않고 중단한다


class FailureStreak:
    """방 열기·저장의 연속 실패를 센다. update(ok)가 한도(FAILURE_LIMIT)에 닿으면 중단 사유를, 아니면 빈 문자열을 돌려준다."""

    def __init__(self) -> None:
        self.count = 0

    def update(self, ok: bool) -> str:
        self.count = 0 if ok else self.count + 1
        return f"방 열기·저장이 연속 {FAILURE_LIMIT}번 실패해 중단" if self.count >= FAILURE_LIMIT else ""


def decide_stop_before(full: bool, since: datetime | None, covered_through: datetime | None) -> datetime | None:
    """마지막 메시지가 이 시각보다 이전인 방이 연달아 나오면 멈춘다. None이면 목록 끝까지 간다.
    전체 백업 → 끝까지. 기간 지정 → 그 날짜. 그 밖 → 지난번 완료한 순회의 기준 시각(없으면 첫 순회이므로 끝까지)."""
    if full:
        return None
    if since is not None:
        return since
    if covered_through is None:
        return None
    return covered_through - MARGIN


@dataclass
class StopRule:
    stop_before: datetime | None
    skip_top: int = 0  # 맨 위에 고정(핀)한 방 등은 최근 순서가 아니라서 멈춤 판단에서 뺀다
    unchanged: int = 0

    def observe(self, row: int, newest: datetime | None) -> bool:
        """방 하나를 내보낸 뒤 호출한다. 멈춰야 하면 True. row는 목록 맨 위가 1인 행 번호."""
        if self.stop_before is None or newest is None or row <= self.skip_top:
            return False
        self.unchanged = self.unchanged + 1 if newest < self.stop_before else 0
        return self.unchanged >= CONSECUTIVE


def load_state(archive: Path) -> dict:
    return read_json(archive / "walk_state.json")


def covered_through(state: dict) -> datetime | None:
    value = state.get("coveredThrough")
    return datetime.fromisoformat(value) if value else None


def _unread_since(state: dict, now: datetime) -> datetime | None:
    """건너뛴 안읽은 방의 새 대화가 시작될 수 있는 가장 이른 시각(한도 적용). 건너뛴 방이 없으면 None."""
    value = state.get("unreadSkippedSince")
    return max(datetime.fromisoformat(value), now - UNREAD_LOOKBACK) if value else None


def walk_baseline(state: dict, now: datetime) -> datetime | None:
    """다음 순회가 내려갈 기준 시각. 지난 순회에서 안읽은 방을 건너뛰었으면, 그 뒤 다른 기기에서 읽은 방도 찾도록 건너뛰기 전의 기준까지 내려간다."""
    covered, unread = covered_through(state), _unread_since(state, now)
    return min(covered, unread) if covered and unread else covered


KEEP = object()  # record_run_start에서 이전 실행의 구간을 그대로 두라는 뜻


def range_start_of(stop_before: datetime | None) -> str | None:
    """실행이 내려가려던 구간의 시작 날짜. None은 목록 전체."""
    return stop_before.date().isoformat() if stop_before else None


def record_run_start(archive: Path, range_start) -> None:
    """새 실행을 시작하며 '지난 실행' 기록을 새로 쓴다. 이전 실행의 실패는 여기서 지워진다.
    range_start: 이번 실행이 내려가려는 구간의 시작 날짜(None은 전체, KEEP은 이전 값 유지: 안읽은 방만 읽는 실행은 구간이 없다)."""
    state = load_state(archive)
    state.pop("failed", None)  # 예전 형식(방 이름·행 번호 목록)
    previous = state.get("lastRun", {})
    state["lastRun"] = {"startedAt": now_iso(),
                        "rangeStart": previous.get("rangeStart") if range_start is KEEP else range_start,
                        "stopped": False, "failed": [], "unopened": 0}
    write_json(archive / "walk_state.json", state)


def record_run_end(archive: Path, stopped: bool, failed: list[str], unopened: int) -> None:
    """실행 결과(멈췄는지, 저장하지 못한 방의 이름, 열지 못한 행 수)를 '지난 실행'에 적는다."""
    state = load_state(archive)
    if "lastRun" in state:
        state["lastRun"].update(stopped=stopped, failed=sorted(set(failed)), unopened=unopened)
        write_json(archive / "walk_state.json", state)


def record_pending(archive: Path, since: datetime | None, reached: datetime | None, unread_left: bool, walk_cut: bool) -> dict:
    """중단되어 저장하지 않고 보관하는 내보내기가 비워 둘 구간을 적는다. 이미 보관 중이던 것이 있으면 더 넓은 쪽으로 합친다.
    since: 내려가려던 구간의 끝(None은 목록 전체), reached: 실제로 확인한 마지막 방의 마지막 대화 시각(모르면 None),
    walk_cut: 목록 순회가 도중에 끊겼는가."""
    state = load_state(archive)
    old = state.get("pending") or {}
    if walk_cut:
        since_text = since.isoformat(timespec="minutes") if since else None
        reached_text = reached.isoformat(timespec="minutes") if reached else None
        if old.get("walkCut"):
            since_text = None if since_text is None or old["since"] is None else min(since_text, old["since"])
            reached_text = min(filter(None, (reached_text, old["reached"])), default=None)
    else:
        since_text, reached_text = old.get("since"), old.get("reached")
    state["pending"] = {"since": since_text, "reached": reached_text, "walkCut": walk_cut or old.get("walkCut", False),
                        "unreadLeft": unread_left or old.get("unreadLeft", False)}
    write_json(archive / "walk_state.json", state)
    return state["pending"]


def clear_pending(archive: Path) -> None:
    state = load_state(archive)
    if state.pop("pending", None) is not None:
        write_json(archive / "walk_state.json", state)


def pending_notice(pending: dict) -> str:
    """보관 중인 내보내기를 지금 저장하면 백업에 무엇이 비는지."""
    lines = []
    if pending.get("walkCut"):
        since, reached = (value.replace("T", " ") if value else None for value in (pending.get("since"), pending.get("reached")))
        if reached is None:
            lines.append("어느 구간이 비는지는 계산하지 못했습니다.")
        elif since is None:
            lines.append(f"마지막 대화가 {reached} 이전인 방 중 아직 확인하지 못한 방이 비게 됩니다.")
        elif reached > since:
            lines.append(f"마지막 대화가 {since} ~ {reached}인 방 중 아직 확인하지 못한 방의 새 대화가 비게 됩니다.")
        else:
            lines.append("확인하려던 구간의 끝까지 내려가서, 비는 구간은 거의 없습니다.")
    if pending.get("unreadLeft"):
        lines.append("열지 않은 안읽은 방은 백업에 없습니다.")
    return " ".join(lines)


def record_pass(archive: Path, started_at: datetime, completed: bool, full: bool, since: datetime | None,
                stop_before: datetime | None = None, skipped_unread: bool = False) -> bool:
    """순회가 끝나면 기준 시각을 갱신한다. 갱신했으면 True.
    목록 끝까지 갔거나 멈춤 규칙으로 끝난 순회만 인정한다. 기간 지정 순회는 지난 기준 시각보다 깊이 내려갔을 때만 인정한다
    (그보다 얕으면 그 아래 방은 확인하지 않았으므로 기준 시각을 앞으로 옮길 수 없다).
    stop_before: 이번 순회가 내려가려던 시각(None은 목록 전체), skipped_unread: 안읽은 방을 건너뛰고 끝났는가."""
    if not completed:
        return False
    state = load_state(archive)
    previous = covered_through(state)
    if since is not None and not full and (previous is None or since > previous):
        return False
    if skipped_unread:
        since_times = filter(None, (previous or started_at - UNREAD_LOOKBACK, _unread_since(state, started_at)))
        state["unreadSkippedSince"] = min(since_times).isoformat(timespec="seconds")
    else:
        _clear_unread_since(state, started_at, stop_before)
    state["coveredThrough"] = started_at.isoformat(timespec="seconds")
    write_json(archive / "walk_state.json", state)
    return True


def record_unread_read(archive: Path, started_at: datetime, stop_before: datetime | None) -> None:
    """순회를 마친 뒤 안읽은 방까지 모두 읽었으면 건너뛴 기록을 지운다."""
    state = load_state(archive)
    if _clear_unread_since(state, started_at, stop_before):
        write_json(archive / "walk_state.json", state)


def _clear_unread_since(state: dict, started_at: datetime, stop_before: datetime | None) -> bool:
    """건너뛴 구간까지 내려간 순회일 때만 기록을 지운다."""
    unread = _unread_since(state, started_at)
    if unread is None or stop_before is not None and stop_before > unread:
        return False
    del state["unreadSkippedSince"]
    return True
