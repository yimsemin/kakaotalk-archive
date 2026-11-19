"""명령줄: snapshot(톡클라우드 수집) / download(첨부 받기) / cleanup(휴지통 정리) / run(순회+저장) / process(받아 둔 내보내기만 저장) / verify(검증) / dashboard(웹 대시보드)."""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

from .cloud import CloudError
from .config import ConfigError, Policy, load_policy
from .control import STOP_KEY, RunControl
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
    run.add_argument("--retry-failed", action="store_true", help="순회하지 않고 walk_state.json의 failed에 있는 방을 이름으로 검색해 다시 내보낸다(읽음 처리됨. 사용자 승인 필요)")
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
    print(report)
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


def _retry(inbox: Path, state: dict, control: RunControl):
    from .ui import retry_and_export

    todo = [t for t in state.get("failed", []) if not t.startswith(("행 ", "("))]
    print(f"실패한 방 {len(todo)}개를 이름으로 검색해 다시 내보냅니다.")
    retry = retry_and_export(inbox, todo, control=control)
    print(f"재시도: 내보냄 {len(retry.exported)}, 못 찾음 {len(retry.not_found)}, 저장 실패 {len(retry.failed)}"
          f"{', 중단: ' + retry.aborted if retry.aborted else ''}")
    if retry.not_found:
        print("못 찾음(검색 결과가 없거나 다른 방):", ", ".join(retry.not_found))
    return retry


def _walk(args, state: dict, policy: Policy, inbox: Path, seconds: float | None, control: RunControl):
    from .ui import walk_and_export
    from .walk_policy import StopRule, covered_through, decide_stop_before, record_pass

    since = datetime.fromisoformat(args.since) if args.since else None
    started_at = datetime.now().replace(microsecond=0)
    stop_before = decide_stop_before(args.full, since, covered_through(state))
    if stop_before is None:
        print("목록 끝까지 처리합니다(전체 백업 또는 첫 순회).")
    else:
        print(f"마지막 메시지가 {stop_before:%Y-%m-%d %H:%M} 이전인 방이 연달아 나오면 멈춥니다.")
    walk = walk_and_export(inbox, args.limit, max_seconds=seconds, stop_rule=StopRule(stop_before, policy.pinned_rows), control=control)
    reason = "목록 끝" if walk.finished else "기준 시각 이전의 방이 연달아 나옴" if walk.stopped_by_rule else \
        walk.aborted or "제한(--limit/--max-minutes)"
    print(f"순회: {walk.rows}행, 내보냄 {len(walk.exported)}, 안읽음 건너뜀 {walk.skipped_unread}, "
          f"내보내기 실패 {len(walk.export_failures)}, 멈춘 이유: {reason}")
    if record_pass(args.archive, state, started_at, walk.finished or walk.stopped_by_rule, args.full, since):
        print(f"기준 시각을 {started_at:%Y-%m-%d %H:%M}로 갱신했습니다.")
    if walk.skipped_unread:
        print(f"안읽은 방 {walk.skipped_unread}개는 건너뛰었습니다. 읽어도 된다면 `run --only-unread`로 따로 읽을 수 있습니다.")
    return walk


def _read_unread(inbox: Path, seconds: float | None, control: RunControl):
    from .ui import read_unread_and_export

    unread = read_unread_and_export(inbox, max_seconds=seconds, control=control)
    print(f"안읽음: 내보냄 {len(unread.exported)}, 실패 {len(unread.export_failures)}, 반복 {unread.rounds}회, "
          f"{'안읽음 탭이 비었습니다' if unread.emptied else '중단: ' + unread.aborted}")
    return unread


def _confirm(args) -> bool:
    print(NOTICE.format(stop_key=STOP_KEY))
    if args.read_unread or args.only_unread or args.retry_failed:
        print(NOTICE_UNREAD)
    return args.yes or input("진행하려면 y를 입력: ").strip().lower() == "y"


def _export_from_kakaotalk(args, policy: Policy, control: RunControl):
    """카카오톡을 조작해 _inbox로 내보낸다. (순회, 안읽음, 재시도 결과, 종료 코드)를 돌려준다."""
    from .walk_policy import load_state

    inbox, state = args.archive / "_inbox", load_state(args.archive)
    seconds = args.max_minutes * 60 if args.max_minutes else None
    walk = unread = retry = None
    code = EXIT_OK
    if args.retry_failed:
        retry = _retry(inbox, state, control)
        code = EXIT_STOPPED if retry.aborted else code
    elif not args.only_unread:
        walk = _walk(args, state, policy, inbox, seconds, control)
        code = EXIT_STOPPED if walk.aborted else code
    if (args.read_unread or args.only_unread) and not control.stopped:  # 사용자가 멈췄으면 안읽은 방은 열지 않는다
        unread = _read_unread(inbox, seconds, control)
        code = code if unread.emptied else EXIT_STOPPED
    return walk, unread, retry, code


def _record_failures(args, saved_titles: set[str], walk=None, unread=None, retry=None) -> None:
    """내보내기에 실패한 방을 walk_state.json의 failed에 쌓는다(이번에 저장된 방은 뺀다)."""
    from .walk_policy import record_failures

    if walk is None and unread is None and retry is None:
        return
    failed = (walk.export_failures if walk else []) + (unread.export_failures if unread else []) + (retry.not_found + retry.failed if retry else [])
    remaining = record_failures(args.archive, failed, saved_titles)
    if remaining:
        print(f"내보내기 실패(누적 {len(remaining)}개, archive/walk_state.json의 failed):", ", ".join(remaining))


def _save_inbox(args, policy: Policy, walk=None, unread=None, retry=None) -> None:
    """_inbox를 매칭·저장하고 보고서를 출력한다."""
    report = process_inbox(args.archive, _cloud_path(args), policy)
    print(report.markdown())
    _record_failures(args, {t for _, t, *_ in report.saved} | {t for t, _ in report.local}, walk, unread, retry)


def _run(args, policy: Policy) -> int:
    if not _confirm(args):
        print("취소했습니다.")
        return EXIT_PROBLEM
    from .ui import UiError  # Windows 전용 의존성은 순회할 때만 불러온다

    control, code = RunControl(args.archive, "run"), EXIT_STOPPED
    try:
        walk, unread, retry, code = _export_from_kakaotalk(args, policy, control)
        if args.inbox_only:
            _record_failures(args, set(), walk, unread, retry)
            print(f"백업은 갱신하지 않았습니다. 내보낸 파일은 {args.archive / '_inbox'}에 있고, 다음 run(또는 process)에서 저장됩니다.")
        else:
            control.update("저장 처리")
            _save_inbox(args, policy, walk, unread, retry)
        if walk is not None and not walk.exported and not walk.stopped_by_rule and not code:
            code = EXIT_NOTHING_DONE
        return code
    except UiError as exc:
        print(f"중단: {exc}", file=sys.stderr)
        code = EXIT_STOPPED
        return code
    finally:
        control.finish(code)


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
