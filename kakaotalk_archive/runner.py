"""`run` 명령의 흐름: 카카오톡 순회 → 안읽은 방 읽기 → 저장 → 실행 기록과 결과 문구.

명령줄 인자(argparse)는 모르고 RunOptions만 받는다. 화면 조작(ui)은 순회할 때만 불러온다(Windows 전용 의존성).
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import ConfigError, Policy
from .control import LOGIN_CODE, STOP_REASON, TIME_LIMIT_REASON, RunControl
from .pipeline import process_inbox
from .rooms import read_marks, write_marks

EXIT_OK = 0
EXIT_PROBLEM = 1  # 취소, 검증에서 의심 항목, 다운로드 실패·요청 제한
EXIT_STOPPED = 2  # 로그인·화면·설정 문제나 연속 실패로 중단
EXIT_NOTHING_DONE = 3  # 순회했지만 거의 아무것도 내보내지 못함


@dataclass(frozen=True)
class RunOptions:
    archive: Path
    cloud: Path
    limit: int | None = None
    full: bool = False
    since: str | None = None
    read_unread: bool = False
    only_unread: bool = False
    max_minutes: float | None = None
    inbox_only: bool = False
    debug: bool = False

    @classmethod
    def from_args(cls, args, cloud: Path) -> "RunOptions":
        return cls(args.archive, cloud, args.limit, args.full, args.since,
                   args.read_unread, args.only_unread, args.max_minutes, args.inbox_only, args.debug)

    @property
    def wants_unread(self) -> bool:
        return self.read_unread or self.only_unread

    @property
    def seconds(self) -> float | None:
        return self.max_minutes * 60 if self.max_minutes else None

    def settings_line(self) -> str:
        """이번 실행의 설정을 한 줄로."""
        scope = ("안읽은 방만" if self.only_unread else "전체" if self.full
                 else f"{self.since} 이후" if self.since else "지난번 이후")
        extra = ["안읽은 방도 읽기" if self.read_unread else "", f"최대 {self.limit}방" if self.limit else "",
                 f"최대 {self.max_minutes:g}분" if self.max_minutes else "", "백업 갱신 안 함" if self.inbox_only else "",
                 "디버그 모드" if self.debug else ""]
        return "설정: " + " · ".join([scope, *filter(None, extra)])


@dataclass
class Exported:
    """카카오톡에서 내보낸 결과. walk·unread는 하지 않은 단계면 None."""

    walk: object | None = None
    unread: object | None = None
    code: int = EXIT_OK
    range_start: object = None  # 이번 실행이 내려가려던 구간의 시작 날짜(walk_policy.KEEP이면 이전 값 유지)
    stop_before: datetime | None = None  # 이번 순회가 내려가려던 시각(None은 목록 전체)
    search_error: str = ""  # 검색 확인을 마치지 못한 이유
    searched: int = 0  # 검색 확인에서 내보낸 수(순회에서 내보낸 방과 겹칠 수 있다)

    @property
    def runs(self) -> list:
        return [r for r in (self.walk, self.unread) if r is not None]

    @property
    def interrupted(self) -> bool:
        """사용자의 멈춤·시간 제한이 아니라 오류로 도중에 끊겼는가."""
        return any(r.aborted not in ("", STOP_REASON, TIME_LIMIT_REASON) for r in self.runs)


# --- 결과 문구 -------------------------------------------------------------------------------

def duration_text(seconds: float) -> str:
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return (f"{hours}시간 " if hours else "") + (f"{minutes}분 " if hours or minutes else "") + f"{secs}초"


def _fail_text(result) -> str:
    """실패의 종류별 개수. 방 창이 열리지 않은 것(이름을 알 수 없음)과 방은 열었지만 저장하지 못한 것을 나눈다."""
    parts = [f"열지 못함 {result.unopened}" if result.unopened else "", f"저장 못함 {len(result.export_failures)}" if result.export_failures else ""]
    return " · ".join(filter(None, parts)) or "없음"


def _failed_clause(result) -> str:
    """요약 줄 끝에 붙는 실패 안내(없으면 빈 문자열). 예: ', 실패 1건(열기 1)'"""
    if not result.failures:
        return ""
    kinds = [f"열기 {result.unopened}" if result.unopened else "", f"저장 {len(result.export_failures)}" if result.export_failures else ""]
    return f", 실패 {result.failures}건({' · '.join(filter(None, kinds))})"


def _walk_outcome(walk) -> tuple[str, str]:
    """순회가 어떻게 끝났는지. 종류: ok(정상) / stopped(사용자가 멈춤) / limit(제한 도달) / aborted(중단)."""
    if walk.finished:
        return "ok", "정상 종료 — 목록 끝까지 처리"
    if walk.stopped_by_rule:
        return "ok", "정상 종료 — 기준 시각 이전의 방이 연달아 나옴"
    if walk.aborted == STOP_REASON:
        return "stopped", "멈춤 — 사용자가 멈춤"
    if walk.aborted:
        return "aborted", f"중단 — {walk.aborted}"
    return "limit", "제한 도달 — 최대 방 수·시간 제한(기준 시각은 갱신하지 않음)"


def _unread_outcome(unread) -> tuple[str, str]:
    if unread.emptied:
        return "ok", "정상 종료 — 안읽음 탭이 비었음"
    if unread.aborted == STOP_REASON:
        return "stopped", "멈춤 — 사용자가 멈춤"
    return "aborted", f"일부 미완료 — {unread.aborted or '안읽음 탭이 비지 않은 채 끝남'}"


def result_line(done: Exported) -> str:
    failures = sum(r.failures for r in done.runs)
    detail = f" ({'; '.join(f'{n} {_fail_text(r)}' for n, r in (('목록', done.walk), ('안읽음', done.unread)) if r is not None and r.failures)})" if failures else ""
    searched = f" · 검색 확인에서 {done.searched}개 다시 내보냄" if done.searched else ""
    return f"결과: 내보낸 방 {sum(len(r.exported) for r in done.runs)}개 · 실패 {failures}건{detail}{searched}"


def final_outcome(control: RunControl, done: Exported) -> tuple[str, str]:
    """화면에 보일 최종 결과. 종료 코드로 짐작하지 않고 단계별 종료 상태에서 만든다."""
    if control.stopped:
        return "stopped", "멈춤 — 사용자가 멈췄습니다. 그때까지 내보낸 내용은 저장했습니다. 같은 구간을 다시 하려면 ‘지난 실행 구간’으로 실행하세요."
    outcomes = [outcome(r) for outcome, r in ((_walk_outcome, done.walk), (_unread_outcome, done.unread)) if r is not None]
    for kind, text in outcomes:
        if kind == "aborted":
            return kind, text
    if done.code == EXIT_NOTHING_DONE:
        return "aborted", "내보낸 방이 거의 없습니다. 카카오톡이 로그인되어 ‘채팅 > 전체’가 보이는지 확인하세요."
    if any(kind == "limit" for kind, _ in outcomes):
        return "limit", " · ".join(text for _, text in outcomes)
    return "ok", "정상 종료 — " + " · ".join(text.removeprefix("정상 종료 — ") for _, text in outcomes)


# --- 단계 ------------------------------------------------------------------------------------

def _walk(opts: RunOptions, policy: Policy, inbox: Path, control: RunControl, stop_before: datetime | None):
    from .ui import walk_and_export
    from .walk_policy import StopRule, record_pass

    since = datetime.fromisoformat(opts.since) if opts.since else None
    started_at = datetime.now().replace(microsecond=0)
    print("[목록 내보내기] 시작")
    print("  " + ("목록 끝까지 처리합니다(전체 백업 또는 첫 실행)." if stop_before is None
                  else f"마지막 메시지가 {stop_before:%Y-%m-%d %H:%M} 이전인 방이 연달아 나오면 멈춥니다."))
    walk = walk_and_export(inbox, opts.limit, max_seconds=opts.seconds, stop_rule=StopRule(stop_before, policy.pinned_rows), control=control)
    print(f"목록 내보내기: 방 {walk.rows}개 확인 완료 (내보냄 {len(walk.exported)} · 안읽어서 건너뜀 {walk.skipped_unread}){_failed_clause(walk)}")
    print(f"[목록 내보내기] 끝 ({_walk_outcome(walk)[1]})")
    if record_pass(opts.archive, started_at, walk.finished or walk.stopped_by_rule, opts.full, since, stop_before, walk.skipped_unread > 0):
        print(f"기준 시각을 {started_at:%Y-%m-%d %H:%M}로 갱신했습니다.")
    else:
        print("기준 시각은 갱신하지 않았습니다(목록을 끝까지 또는 기준 시각까지 보지 않았거나, 지난 기준 시각보다 얕은 기간 지정).")
    if walk.skipped_unread and not opts.read_unread:
        print("건너뛴 방은 읽은 뒤 다시 실행하면 백업합니다(마지막 대화가 30일 이내인 방). 그보다 오래된 방은 --since로 날짜를 지정하세요.")
        print("안읽은 방도 백업하려면 ‘안읽은 방도 읽어서 백업’(명령줄은 --read-unread)을 켜고 실행하세요. 읽음 처리됩니다.")
    return walk


def _read_unread(opts: RunOptions, inbox: Path, control: RunControl, walk):
    from .ui import read_unread_and_export

    print("[안읽은 방 읽기] 시작")
    print("  안읽음 탭을 위에서부터 하나씩 읽습니다" + (f"(목록에서 건너뛴 {walk.skipped_unread}개 + 그 사이 새로 온 방). " if walk else ". ")
          + "읽는 동안 새 대화가 오면 다시 처리하므로 개수는 달라질 수 있습니다.")
    unread = read_unread_and_export(inbox, max_seconds=opts.seconds, control=control)
    print(f"안읽은 방 읽기 {unread.rounds}번 시도 완료 (내보냄 {len(unread.exported)}){_failed_clause(unread)}")
    print(f"[안읽은 방 읽기] 끝 ({_unread_outcome(unread)[1]})")
    return unread


def _export_from_kakaotalk(opts: RunOptions, policy: Policy, control: RunControl) -> Exported:
    """카카오톡을 조작해 _inbox로 내보낸다."""
    from .ui import kakaotalk_version
    from .walk_policy import KEEP, decide_stop_before, load_state, range_start_of, record_run_start, record_unread_read, walk_baseline

    print(f"카카오톡 PC 버전: {kakaotalk_version()}")
    inbox, state = opts.archive / "_inbox", load_state(opts.archive)
    since = datetime.fromisoformat(opts.since) if opts.since else None
    started_at = datetime.now().replace(microsecond=0)
    stop_before = decide_stop_before(opts.full, since, walk_baseline(state, started_at))
    done = Exported(range_start=KEEP if opts.only_unread else range_start_of(stop_before), stop_before=stop_before)
    record_run_start(opts.archive, done.range_start)  # 이전 실행의 실패 기록은 여기서 사라진다
    if policy.uses_people:  # 검색 확인을 마치기 전에 끊겨도 대상이 아닌 방의 내보내기를 지우지 않게 먼저 적는다
        write_marks(inbox, read_marks(inbox) | {"verified": False, "error": "", "skippedUnread": 0})
    if not opts.only_unread:
        done.walk = _walk(opts, policy, inbox, control, stop_before)
        done.code = EXIT_STOPPED if done.walk.aborted else done.code
    if opts.wants_unread and not control.stopped:  # 사용자가 멈췄으면 안읽은 방은 열지 않는다
        if done.walk and done.walk.aborted:  # 열기·저장이 계속 실패한 상태에서 열면 저장하지 못한 채 읽음 처리만 된다
            print("목록 내보내기가 중단되어 안읽은 방은 열지 않았습니다.")
        else:
            done.unread = _read_unread(opts, inbox, control, done.walk)
            done.code = done.code if done.unread.emptied else EXIT_STOPPED
            if done.walk and (done.walk.finished or done.walk.stopped_by_rule) and done.unread.emptied and not done.unread.failures:
                record_unread_read(opts.archive, started_at, stop_before)
    if policy.uses_people and not control.stopped and not done.interrupted:
        _verify_by_search(opts, policy, control, done)
    return done


def _verify_by_search(opts: RunOptions, policy: Policy, control: RunControl, done: Exported) -> None:
    """사람 조건의 이름을 카카오톡에서 검색해 나온 방도 내보낸다(말한 적 없는 참여자를 찾는다). 결과는 _inbox의 표시에 남긴다."""
    from .ui import search_and_export

    inbox = opts.archive / "_inbox"
    marks = read_marks(inbox)
    found, error, skipped = marks.get("found", {}), "", 0
    print("[검색 확인] 시작")
    names = sorted({name for rule in policy.rules for name in rule})
    for index, name in enumerate(names, 1):
        control.stage("search", current=index, total=len(names))
        result = search_and_export(inbox, name, opts.wants_unread, max_seconds=opts.seconds, control=control)
        for path in result.exported:
            found.setdefault(path.name, []).append(name)
        skipped += result.skipped_unread
        done.searched += len(result.exported)
        print(f"  '{name}': 검색된 방 {len(result.exported)}개 내보냄" + (f" · 안읽어서 건너뜀 {result.skipped_unread}" if result.skipped_unread else "")
              + _failed_clause(result))
        error = result.aborted or (f"방 {result.failures}개를 내보내지 못함" if result.failures else "")
        write_marks(inbox, marks | {"found": found, "error": error, "skippedUnread": skipped})
        if error:
            break
    write_marks(inbox, marks | {"verified": not error, "found": found, "error": error, "skippedUnread": skipped})
    print(f"[검색 확인] 끝 ({'중단 — ' + error if error else '정상 종료'})")
    done.search_error = error
    if error and not done.code:
        done.code = EXIT_PROBLEM


def _record_run_end(opts: RunOptions, control: RunControl, saved_titles: set[str], done: Exported) -> None:
    """'지난 실행'에 결과를 적고, 실패한 방이 있으면 다시 하는 방법을 알린다(이번에 저장된 방은 실패에서 뺀다)."""
    from .walk_policy import KEEP, load_state, record_run_end

    failed = sorted({t for r in done.runs for t in r.export_failures} - saved_titles)
    unopened = sum(r.unopened for r in done.runs)
    record_run_end(opts.archive, control.stopped, failed, unopened)
    if failed or unopened:
        range_start = load_state(opts.archive).get("lastRun", {}).get("rangeStart") if done.range_start is KEEP else done.range_start
        again = f"--since {range_start}" if range_start else "--full"
        print(f"실패한 방은 같은 구간을 다시 내보내면 됩니다: `run {again}`(화면에서는 ‘지난 실행 구간’)"
              + (f". 저장하지 못한 방: {', '.join(failed)}" if failed else ""))


def _require_snapshot(cloud: Path) -> None:
    if not cloud.exists():
        raise ConfigError(f"톡클라우드 목록이 없습니다({cloud}). 먼저 ‘톡클라우드 목록 수집’(명령줄은 snapshot --headed)을 실행하세요.")


def save_inbox(archive: Path, cloud: Path, policy: Policy) -> set[str]:
    """_inbox를 매칭·저장하고 보고서를 출력한다. 저장된 방의 제목을 돌려준다."""
    from .walk_policy import clear_pending

    _require_snapshot(cloud)
    print("[저장] 시작")
    report = process_inbox(archive, cloud, policy)
    clear_pending(archive)
    print(report.summary())
    print("[저장] 끝 (정상 종료)")
    return {t for _, t, *_ in report.saved} | {t for t, _ in report.local}


def _hold_exports(opts: RunOptions, policy: Policy, done: Exported) -> str:
    """중단된 실행의 내보내기를 저장하지 않고 보관한다. 저장하면 비게 되는 구간을 알리고 그 문구를 돌려준다."""
    from .parser import newest_message_time_of_file
    from .walk_policy import pending_notice, record_pending

    walk, reached = done.walk, None
    walk_cut = walk is not None and bool(walk.aborted)
    if walk_cut and walk.exported and walk.rows > policy.pinned_rows:  # 고정한 방은 최근 순서가 아니라 기준이 못 된다
        reached = newest_message_time_of_file(walk.exported[-1])
    unread_left = done.unread is not None and not done.unread.emptied or walk_cut and (opts.wants_unread or walk.skipped_unread > 0)
    notice = pending_notice(record_pending(opts.archive, done.stop_before, reached, unread_left, walk_cut))
    count = len(list((opts.archive / "_inbox").glob("*.txt")))
    print(f"[저장] 보류 — 내보낸 파일 {count}개를 아직 백업에 저장하지 않았습니다.")
    print(f"  지금 저장하면: {notice}")
    print("  같은 구간을 다시 내보내 끝까지 마치면 비는 구간이 채워지고, 보관한 파일도 함께 저장됩니다.")
    return notice


def _save_now() -> bool:
    return input("지금 백업에 저장할까요? [y/N] ").strip().lower() in ("y", "yes")


def run_backup(opts: RunOptions, policy: Policy, echo_settings: bool) -> int:
    """순회·저장·기록을 마치고 종료 코드를 돌려준다. echo_settings: 확인 질문에서 설정을 보여 주지 않았으면 여기서 보인다."""
    from .ui import LoginRequired, UiError  # Windows 전용 의존성은 순회할 때만 불러온다

    started = datetime.now()
    print(f"시작 ({started:%Y-%m-%d})")
    if echo_settings:
        print(opts.settings_line())
    control, code, outcome = RunControl(opts.archive, "run", debug=opts.debug), EXIT_STOPPED, ("aborted", "중단")
    error_code = ""
    try:
        if not opts.inbox_only:
            _require_snapshot(opts.cloud)  # 몇 시간 내보낸 뒤 저장하지 못하는 일이 없게 먼저 본다
        done = _export_from_kakaotalk(opts, policy, control)
        saved: set[str] = set()
        held = False
        if done.interrupted and not opts.inbox_only and any((opts.archive / "_inbox").glob("*.txt")):
            _hold_exports(opts, policy, done)
            # 확인 질문에 답한 실행(--yes가 아님)만 바로 묻는다. 그 밖에는 나중에 화면이나 process로 저장한다
            if not echo_settings and _save_now():
                control.update("save")
                saved = save_inbox(opts.archive, opts.cloud, policy)
            else:
                held = True
                print("  나중에 저장하려면 대시보드의 [지금 백업에 저장] 또는 `process` 명령을 쓰세요.")
        elif opts.inbox_only:
            print(f"[저장] 건너뜀 (백업은 갱신하지 않음) — 내보낸 파일은 {opts.archive / '_inbox'}에 있고, 다음 run(또는 process)에서 저장됩니다.")
        else:
            control.update("save")
            saved = save_inbox(opts.archive, opts.cloud, policy)
        _record_run_end(opts, control, saved, done)
        walk = done.walk
        if walk is not None and not walk.exported and not walk.stopped_by_rule and not done.code:
            done.code = EXIT_NOTHING_DONE
        code, outcome = done.code, final_outcome(control, done)
        if done.search_error:
            outcome = "aborted", f"{outcome[1]} · 카카오톡 검색 확인은 마치지 못했습니다({done.search_error})."
        if held:
            outcome = outcome[0], f"{outcome[1]} · 내보낸 파일은 아직 백업에 저장하지 않았습니다."
        print(result_line(done))
        return code
    except (UiError, ConfigError) as exc:
        print(f"중단: {exc}", file=sys.stderr)
        code, outcome = EXIT_STOPPED, ("aborted", f"중단: {exc}")
        error_code = LOGIN_CODE if isinstance(exc, LoginRequired) else ""
        return code
    finally:
        print(f"종료 (소요 {duration_text((datetime.now() - started).total_seconds())}, {outcome[1]})")
        control.finish(code, outcome, error_code)
