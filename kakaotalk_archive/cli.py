"""명령줄: snapshot(톡클라우드 수집) / download(첨부 받기) / cleanup(휴지통 정리) / run(순회+저장) / process(받아 둔 내보내기만 저장) / verify(검증) / dashboard(웹 대시보드)."""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

from .cloud import CloudError
from .config import ConfigError, Policy, load_policy
from .control import STOP_KEY, STOP_REASON, RunControl
from .pipeline import process_inbox

EXIT_OK = 0
EXIT_PROBLEM = 1  # 취소, 검증에서 의심 항목, 다운로드 실패·요청 제한
EXIT_STOPPED = 2  # 로그인·화면·설정 문제나 연속 실패로 중단
EXIT_NOTHING_DONE = 3  # 순회했지만 거의 아무것도 내보내지 못함

NOTICE = """\
실행 전 확인
- 이 도구는 방을 하나씩 열어 대화를 내보냅니다. 연 방은 읽음 처리되어 상대에게 읽음으로 보일 수 있습니다.
- 안읽음 방은 열지 않고 건너뜁니다(끝에 개수를 보고합니다).
- 지난번에 확인한 시각 이후에 바뀐 방만 처리하고, 그 이전 방이 연달아 나오면 멈춥니다(--full은 끝까지, --since는 그 날짜까지).
- 카카오톡 PC가 로그인되어 '채팅' 탭의 '전체'가 보이는 상태여야 합니다.
- 열려 있는 대화방 창은 모두 닫아 두세요. 열려 있는 방은 작업 중 자동으로 닫히며 입력 중이던 내용이 사라질 수 있습니다.
- 실행 중에는 마우스와 키보드를 건드리지 마세요. 절전이 꺼져 있어야 합니다.
- 진행되는 동안 휴대폰이나 다른 기기에서 대화를 읽거나 보내지 마세요. 목록 순서와 안읽음 상태가 바뀌어 방을 놓칠 수 있습니다.
- 멈추려면 {stop_key} 키를 누르세요. 처리 중이던 방까지 마치고 멈추며, 그때까지 내보낸 내용은 저장합니다.
"""

NOTICE_UNREAD = """\
안읽은 방 읽기 (사용자가 읽기를 승인한 경우)
- 안읽은 방을 열어 대화를 내보내므로 그 방들이 읽음 처리됩니다. 상대에게 읽음으로 보일 수 있습니다.
- 이 작업이 도는 동안 폰이나 다른 기기·방법으로 메시지를 읽지 마세요. 읽으면 안읽음 목록이 바뀌어 놓칠 수 있습니다.
- 최대한 가만히 두세요. 안읽음이 모두 없어질 때까지 (새 대화가 오면 다시 위에서부터) 반복하므로 오래 걸릴 수 있습니다.
"""

CLOUD_HELP = "톡클라우드 스냅샷 JSON (기본 <archive>/cloud_snapshot.json)"


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="kakaotalk_archive")
    ap.add_argument("--archive", type=Path, default=Path("archive"), help="백업 폴더 (기본 archive)")
    ap.add_argument("--config", type=Path, default=Path("config.local.toml"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="목록을 순회해 내보낸 뒤 저장한다")
    run.add_argument("--cloud", type=Path, help=CLOUD_HELP)
    run.add_argument("--limit", type=int, help="처리할 최대 행 수(시험용)")
    run.add_argument("--full", action="store_true", help="전체 백업: 지난 기준 시각과 상관없이 목록 끝까지 모든 방을 처리한다")
    run.add_argument("--since", help="이 날짜(YYYY-MM-DD)까지만 내려간다. 마지막 메시지가 그보다 오래된 방이 연달아 나오면 멈춘다")
    run.add_argument("--read-unread", action="store_true", help="일반 순회 뒤, 안읽음 탭을 위에서부터 읽어 백업한다(읽음 처리됨. 사용자 승인 필요)")
    run.add_argument("--only-unread", action="store_true", help="안읽은 방만 읽어 백업한다(읽음 처리됨. 사용자 승인 필요)")
    run.add_argument("--max-minutes", type=float, help="이 시간(분)이 지나면 처리 중이던 방까지 마치고 멈춘다")
    run.add_argument("--inbox-only", action="store_true", help="내보내기만 하고 백업은 갱신하지 않는다(내보낸 파일은 <archive>/_inbox에 남고, 다음 run·process 때 저장된다)")
    run.add_argument("--yes", action="store_true", help="확인 질문 없이 진행")
    snap = sub.add_parser("snapshot", help="톡클라우드에서 방 목록·첨부 파일명 스냅샷을 모은다")
    snap.add_argument("--out", type=Path, help="저장 위치 (기본 <archive>/cloud_snapshot.json)")
    snap.add_argument("--profile", type=Path, default=Path(".browser-profile"))
    snap.add_argument("--limit", type=int, help="파일명을 모을 최대 방 수(시험용)")
    snap.add_argument("--headed", action="store_true", help="Chrome 창을 띄운다(처음 로그인할 때)")
    dl = sub.add_parser("download", help="톡클라우드의 첨부 파일·사진·동영상을 방 폴더로 받는다(읽기 전용)")
    dl.add_argument("--profile", type=Path, default=Path(".browser-profile"))
    dl.add_argument("--room", action="append", help="이 방 ID만 받는다(여러 번 지정 가능)")
    dl.add_argument("--limit-rooms", type=int, help="받을 최대 방 수(시험용)")
    dl.add_argument("--full", action="store_true", help="전체 점검: 방이 바뀌지 않았어도 모든 항목을 조회해 빠진 것·크기가 다른 것을 받는다")
    dl.add_argument("--dry-run", action="store_true", help="받지 않고 개수·용량만 센다")
    dl.add_argument("--headed", action="store_true", help="Chrome 창을 띄운다(처음 로그인할 때)")
    dl.add_argument("--delay", type=float, default=0.5, help="작업자마다 요청 전 기본 대기(초, 기본 0.5. 실제는 0.5~1.5배로 흔들림, 429를 만나면 늘어남)")
    dl.add_argument("--workers", type=int, default=5, choices=range(1, 6), help="동시에 받는 항목 수(기본 5, 최대 5)")
    dl.add_argument("--max-items", type=int, default=0, help="이번 실행에서 받을 최대 항목 수(0=제한 없음)")
    dl.add_argument("--max-gb", type=float, default=0, help="이번 실행에서 받을 최대 용량(GB, 0=제한 없음)")
    ver = sub.add_parser("verify", help="백업을 검증해 일치/의심/판정 불가를 보고한다(읽기 전용)")
    ver.add_argument("--hash", action="store_true", help="받은 파일의 SHA-256을 다시 계산한다(오래 걸림)")
    clean = sub.add_parser("cleanup", help="로컬에 검증된 톡클라우드 항목을 지정한 방에서 휴지통으로 옮긴다(기본 dry-run)")
    clean.add_argument("--room", required=True, help="정리할 방 ID(설정의 [cleanup] allow에 있어야 함)")
    clean.add_argument("--kind", choices=("files", "media", "all"), default="all", help="정리할 종류(기본 all)")
    clean.add_argument("--limit", type=int, default=0, help="후보를 오래된 순으로 이 개수까지만(시험용, 0=제한 없음)")
    clean.add_argument("--approve", metavar="토큰", help="dry-run이 보여 준 승인 토큰. 있어야만 실제로 휴지통으로 옮긴다")
    clean.add_argument("--profile", type=Path, default=Path(".browser-profile"))
    clean.add_argument("--headed", action="store_true", help="Chrome 창을 띄운다(처음 로그인할 때)")
    proc = sub.add_parser("process", help="archive/_inbox의 내보내기를 매칭·저장한다")
    proc.add_argument("--cloud", type=Path, help=CLOUD_HELP)
    dash = sub.add_parser("dashboard", help="웹 대시보드를 연다(이 창이 켜져 있는 동안만 동작하고, 창을 닫으면 꺼진다)")
    dash.add_argument("--port", type=int, default=8765, help="시작할 포트(사용 중이면 다음 번호, 기본 8765)")
    dash.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않는다")
    return ap


def _cloud_path(args) -> Path:
    return args.cloud or args.archive / "cloud_snapshot.json"  # run·process의 --cloud


def _snapshot(args) -> int:
    from .cloud import collect_snapshot  # Playwright는 이 명령에서만 불러온다

    out = args.out or args.archive / "cloud_snapshot.json"
    snapshot = asyncio.run(collect_snapshot(args.profile, out, args.limit, headed=args.headed))
    print(f"저장: {out} (방 {len(snapshot['rooms'])}개, 전체 수집 {'예' if snapshot['complete'] else '아니오(시험용)'})")
    return EXIT_OK


def _verify(args) -> int:
    from .jsonio import write_text
    from .verify import markdown, verify_archive

    report = markdown(results := verify_archive(args.archive, args.hash), args.hash)
    write_text(args.archive / "verify.md", report)
    print(report.splitlines()[2].lstrip("- ") + f"\n자세한 내용: {args.archive / 'verify.md'}")  # 방별 내용은 파일에만 쓴다
    return EXIT_PROBLEM if any(r.status == "의심" for r in results) else EXIT_OK


def _download(args, policy: Policy) -> int:
    from .download import run_download

    stats = asyncio.run(run_download(args.profile, args.archive, set(args.room or ()), policy, args.limit_rooms, args.dry_run, args.headed,
                                     delay=args.delay, max_items=args.max_items, max_gb=args.max_gb, workers=args.workers, full=args.full))
    print(f"{'받을 항목' if args.dry_run else '받음'} {stats.downloaded}개 ({stats.bytes / 1e6:.1f} MB), 이미 있어 건너뜀 {stats.skipped}, 목록 크기와 달라 표시함 {stats.size_differs}, 실패 {len(stats.failed)}")
    print(f"방×종류: 변경 없음 {stats.rooms_unchanged}, 새 항목만 확인 {stats.rooms_quick}, 전체 점검 {stats.rooms_full}")
    if stats.stopped:
        print("멈춤:", stats.stopped)
    for line in stats.failed[:30]:
        print("  실패:", line)
    return EXIT_PROBLEM if stats.failed or stats.rate_limited else EXIT_OK


def _cleanup(args, policy: Policy) -> int:
    from .cleanup import run_cleanup  # Playwright는 승인 후 실행에서만 쓰인다

    kinds = {"files": ("FILE",), "media": ("MEDIA",), "all": ("FILE", "MEDIA")}[args.kind]
    plan = asyncio.run(run_cleanup(args.profile, args.archive, args.room, policy, kinds, args.limit, args.approve, args.headed))
    for line in plan.skipped[:30]:
        print("  후보 제외:", line)
    return EXIT_OK


def _duration(seconds: float) -> str:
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


def _walk(args, policy: Policy, inbox: Path, seconds: float | None, control: RunControl, stop_before: datetime | None):
    from .ui import walk_and_export
    from .walk_policy import StopRule, record_pass

    since = datetime.fromisoformat(args.since) if args.since else None
    started_at = datetime.now().replace(microsecond=0)
    print("[목록 순회] 시작")
    print("  " + ("목록 끝까지 처리합니다(전체 백업 또는 첫 순회)." if stop_before is None
                  else f"마지막 메시지가 {stop_before:%Y-%m-%d %H:%M} 이전인 방이 연달아 나오면 멈춥니다."))
    walk = walk_and_export(inbox, args.limit, max_seconds=seconds, stop_rule=StopRule(stop_before, policy.pinned_rows), control=control)
    print(f"목록 순회 {walk.rows}행 완료 (내보냄 {len(walk.exported)} · 안읽어서 건너뜀 {walk.skipped_unread}){_failed_clause(walk)}")
    print(f"[목록 순회] 끝 ({_walk_outcome(walk)[1]})")
    if record_pass(args.archive, started_at, walk.finished or walk.stopped_by_rule, args.full, since):
        print(f"기준 시각을 {started_at:%Y-%m-%d %H:%M}로 갱신했습니다.")
    else:
        print("기준 시각은 갱신하지 않았습니다(목록을 끝까지 또는 기준 시각까지 보지 않았거나, 지난 기준 시각보다 얕은 기간 지정).")
    if walk.skipped_unread and not args.read_unread:
        print("안읽은 방도 백업하려면 ‘안읽은 방도 읽어서 백업’(명령줄은 --read-unread)을 켜고 실행하세요. 읽음 처리됩니다.")
    return walk


def _read_unread(args, inbox: Path, seconds: float | None, control: RunControl, walk):
    from .ui import read_unread_and_export

    print("[안읽은 방 읽기] 시작")
    print("  안읽음 탭을 위에서부터 하나씩 읽습니다" + (f"(순회에서 건너뛴 {walk.skipped_unread}개 + 그 사이 새로 온 방). " if walk else ". ")
          + "읽는 동안 새 대화가 오면 다시 처리하므로 개수는 달라질 수 있습니다.")
    unread = read_unread_and_export(inbox, max_seconds=seconds, control=control)
    print(f"안읽은 방 읽기 {unread.rounds}번 시도 완료 (내보냄 {len(unread.exported)}){_failed_clause(unread)}")
    print(f"[안읽은 방 읽기] 끝 ({_unread_outcome(unread)[1]})")
    return unread


def _settings_line(args) -> str:
    """이번 실행의 설정을 한 줄로."""
    scope = ("안읽은 방만" if args.only_unread else "전체" if args.full
             else f"{args.since} 이후" if args.since else "지난번 이후")
    extra = ["안읽은 방도 읽기" if args.read_unread else "", f"최대 {args.limit}방" if args.limit else "",
             f"최대 {args.max_minutes:g}분" if args.max_minutes else "", "_inbox에만 저장" if args.inbox_only else ""]
    return "설정: " + " · ".join([scope, *filter(None, extra)])


def _confirm(args) -> bool:
    if args.yes:  # 안내는 확인을 받을 때만 보인다(대시보드는 화면에서 이미 확인함)
        return True
    print(NOTICE.format(stop_key=STOP_KEY))
    if args.read_unread or args.only_unread:
        print(NOTICE_UNREAD)
    print(_settings_line(args))
    return input("진행하려면 y를 입력: ").strip().lower() == "y"


def _export_from_kakaotalk(args, policy: Policy, control: RunControl):
    """카카오톡을 조작해 _inbox로 내보낸다. (순회, 안읽음 결과, 종료 코드, 이번 구간의 시작 날짜)를 돌려준다."""
    from .ui import kakaotalk_version
    from .walk_policy import KEEP, covered_through, decide_stop_before, load_state, range_start_of, record_run_start

    print(f"카카오톡 PC 버전: {kakaotalk_version()}")
    inbox, state = args.archive / "_inbox", load_state(args.archive)
    seconds = args.max_minutes * 60 if args.max_minutes else None
    since = datetime.fromisoformat(args.since) if args.since else None
    stop_before = decide_stop_before(args.full, since, covered_through(state))
    range_start = KEEP if args.only_unread else range_start_of(stop_before)
    record_run_start(args.archive, range_start)  # 이전 실행의 실패 기록은 여기서 사라진다
    walk = unread = None
    code = EXIT_OK
    if not args.only_unread:
        walk = _walk(args, policy, inbox, seconds, control, stop_before)
        code = EXIT_STOPPED if walk.aborted else code
    if (args.read_unread or args.only_unread) and not control.stopped:  # 사용자가 멈췄으면 안읽은 방은 열지 않는다
        unread = _read_unread(args, inbox, seconds, control, walk)
        code = code if unread.emptied else EXIT_STOPPED
    return walk, unread, code, range_start


def _record_run_end(args, control: RunControl, saved_titles: set[str], range_start, walk=None, unread=None) -> None:
    """'지난 실행'에 결과를 적고, 실패한 방이 있으면 다시 하는 방법을 알린다(이번에 저장된 방은 실패에서 뺀다)."""
    from .walk_policy import KEEP, load_state, record_run_end

    runs = [r for r in (walk, unread) if r is not None]
    failed = sorted({t for r in runs for t in r.export_failures} - saved_titles)
    unopened = sum(r.unopened for r in runs)
    record_run_end(args.archive, control.stopped, failed, unopened)
    if failed or unopened:
        if range_start is KEEP:
            range_start = load_state(args.archive).get("lastRun", {}).get("rangeStart")
        again = f"--since {range_start}" if range_start else "--full"
        print(f"실패한 방은 같은 구간을 다시 내보내면 됩니다: `run {again}`(화면에서는 ‘지난 실행 구간’)"
              + (f". 저장하지 못한 방: {', '.join(failed)}" if failed else ""))


def _result_line(walk, unread) -> str:
    runs = [r for r in (walk, unread) if r is not None]
    failures = sum(r.failures for r in runs)
    detail = f" ({'; '.join(f'{n} {_fail_text(r)}' for n, r in (('순회', walk), ('안읽음', unread)) if r is not None and r.failures)})" if failures else ""
    return f"결과: 내보낸 방 {sum(len(r.exported) for r in runs)}개 · 실패 {failures}건{detail}"


def _final_outcome(control: RunControl, code: int, walk, unread) -> tuple[str, str]:
    """화면에 보일 최종 결과. 종료 코드로 짐작하지 않고 단계별 종료 상태에서 만든다."""
    if control.stopped:
        return "stopped", "멈춤 — 사용자가 멈췄습니다. 그때까지 내보낸 내용은 저장했습니다. 같은 구간을 다시 하려면 ‘지난 실행 구간’으로 실행하세요."
    outcomes = [outcome(r) for outcome, r in ((_walk_outcome, walk), (_unread_outcome, unread)) if r is not None]
    for kind, text in outcomes:
        if kind == "aborted":
            return kind, text
    if code == EXIT_NOTHING_DONE:
        return "aborted", "내보낸 방이 거의 없습니다. 카카오톡이 로그인되어 ‘채팅 > 전체’가 보이는지 확인하세요."
    if any(kind == "limit" for kind, _ in outcomes):
        return "limit", " · ".join(text for _, text in outcomes)
    return "ok", "정상 종료 — " + " · ".join(text.removeprefix("정상 종료 — ") for _, text in outcomes)


def _save_inbox(args, policy: Policy) -> set[str]:
    """_inbox를 매칭·저장하고 보고서를 출력한다. 저장된 방의 제목을 돌려준다."""
    print("[저장] 시작")
    report = process_inbox(args.archive, _cloud_path(args), policy)
    print(report.summary())
    print("[저장] 끝 (정상 종료)")
    return {t for _, t, *_ in report.saved} | {t for t, _ in report.local}


def _run(args, policy: Policy) -> int:
    if not _confirm(args):
        print("취소했습니다.")
        return EXIT_PROBLEM
    from .ui import UiError  # Windows 전용 의존성은 순회할 때만 불러온다

    started = datetime.now()
    print(f"시작 ({started:%Y-%m-%d})")
    if args.yes:
        print(_settings_line(args))
    control, code, outcome = RunControl(args.archive, "run"), EXIT_STOPPED, ("aborted", "중단")
    try:
        walk, unread, code, range_start = _export_from_kakaotalk(args, policy, control)
        saved: set[str] = set()
        if args.inbox_only:
            print(f"[저장] 건너뜀 (백업은 갱신하지 않음) — 내보낸 파일은 {args.archive / '_inbox'}에 있고, 다음 run(또는 process)에서 저장됩니다.")
        else:
            control.update("저장 처리")
            saved = _save_inbox(args, policy)
        _record_run_end(args, control, saved, range_start, walk, unread)
        if walk is not None and not walk.exported and not walk.stopped_by_rule and not code:
            code = EXIT_NOTHING_DONE
        outcome = _final_outcome(control, code, walk, unread)
        print(_result_line(walk, unread))
        return code
    except UiError as exc:
        print(f"중단: {exc}", file=sys.stderr)
        code, outcome = EXIT_STOPPED, ("aborted", f"중단: {exc}")
        return code
    finally:
        print(f"종료 (소요 {_duration((datetime.now() - started).total_seconds())}, {outcome[1]})")
        control.finish(code, outcome)


def _dashboard(args) -> int:
    from .dashboard import serve

    return serve(args.archive, args.config, args.port, open_browser=not args.no_browser)


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        if args.cmd == "snapshot":
            return _snapshot(args)
        if args.cmd == "verify":
            return _verify(args)
        if args.cmd == "dashboard":
            return _dashboard(args)
        policy = load_policy(args.config)
        if args.cmd == "download":
            return _download(args, policy)
        if args.cmd == "cleanup":
            return _cleanup(args, policy)
        if args.cmd == "run":
            return _run(args, policy)
        _save_inbox(args, policy)
        return EXIT_OK
    except (CloudError, ConfigError) as exc:
        print(f"중단: {exc}", file=sys.stderr)
        return EXIT_STOPPED


if __name__ == "__main__":
    raise SystemExit(main())
