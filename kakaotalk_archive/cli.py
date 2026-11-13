"""명령줄: snapshot(톡클라우드 수집) / run(순회+저장) / process(받아 둔 내보내기만 저장)."""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

from .pipeline import load_policy, process_inbox

NOTICE = """\
실행 전 확인
- 이 도구는 방을 하나씩 열어 대화를 내보냅니다. 연 방은 읽음 처리되어 상대에게 읽음으로 보일 수 있습니다.
- 안읽음 방은 열지 않고 건너뜁니다(끝에 개수를 보고합니다).
- 지난번에 확인한 시각 이후에 바뀐 방만 처리하고, 그 이전 방이 연달아 나오면 멈춥니다(--full은 끝까지, --since는 그 날짜까지).
- 카카오톡 PC가 로그인되어 '채팅' 탭의 '전체'가 보이는 상태여야 합니다.
- 실행 중에는 마우스와 키보드를 건드리지 마세요. 절전이 꺼져 있어야 합니다.
"""

NOTICE_UNREAD = """\
안읽은 방 읽기 (사용자가 읽기를 승인한 경우)
- 안읽은 방을 열어 대화를 내보내므로 그 방들이 읽음 처리됩니다. 상대에게 읽음으로 보일 수 있습니다.
- 이 작업이 도는 동안 폰이나 다른 기기·방법으로 메시지를 읽지 마세요. 읽으면 안읽음 목록이 바뀌어 놓칠 수 있습니다.
- 최대한 가만히 두세요. 안읽음이 모두 없어질 때까지 (새 대화가 오면 다시 위에서부터) 반복하므로 오래 걸릴 수 있습니다.
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kakaotalk_archive")
    ap.add_argument("--archive", type=Path, default=Path("archive"), help="백업 폴더 (기본 archive)")
    ap.add_argument("--config", type=Path, default=Path("config.local.toml"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="목록을 순회해 내보낸 뒤 저장한다")
    run.add_argument("--cloud", type=Path, required=True, help="톡클라우드 스냅샷 JSON")
    run.add_argument("--limit", type=int, help="처리할 최대 행 수(시험용)")
    run.add_argument("--full", action="store_true", help="전체 백업: 지난 기준 시각과 상관없이 목록 끝까지 모든 방을 처리한다")
    run.add_argument("--since", help="이 날짜(YYYY-MM-DD)까지만 내려간다. 마지막 메시지가 그보다 오래된 방이 연달아 나오면 멈춘다")
    run.add_argument("--read-unread", action="store_true", help="일반 순회 뒤, 안읽음 탭을 위에서부터 읽어 백업한다(읽음 처리됨. 사용자 승인 필요)")
    run.add_argument("--retry-failed", action="store_true", help="순회하지 않고 walk_state.json의 failed에 있는 방을 이름으로 검색해 다시 내보낸다(읽음 처리됨. 사용자 승인 필요)")
    run.add_argument("--only-unread", action="store_true", help="안읽은 방만 읽어 백업한다(읽음 처리됨. 사용자 승인 필요)")
    run.add_argument("--max-minutes", type=float, help="이 시간(분)이 지나면 처리 중이던 방까지 마치고 멈춘다")
    run.add_argument("--yes", action="store_true", help="확인 질문 없이 진행")
    snap = sub.add_parser("snapshot", help="톡클라우드에서 방 목록·첨부 파일명 스냅샷을 모은다")
    snap.add_argument("--out", type=Path, default=Path("archive/cloud_snapshot.json"))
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
    proc =sub.add_parser("process", help="archive/_inbox의 내보내기를 매칭·저장한다")
    proc.add_argument("--cloud", type=Path, required=True)
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

    if args.cmd == "snapshot":
        from .cloud import collect_snapshot  # Playwright는 이 명령에서만 불러온다

        try:
            snapshot = collect_snapshot(args.profile, args.out, args.limit, headed=args.headed)
        except RuntimeError as exc:
            print(f"중단: {exc}", file=sys.stderr)
            return 2
        print(f"저장: {args.out} (방 {len(snapshot['rooms'])}개, 전체 수집 {'예' if snapshot['complete'] else '아니오(시험용)'})")
        return 0

    if args.cmd == "verify":
        from .verify import markdown, verify_archive

        report = markdown(results := verify_archive(args.archive, args.hash), args.hash)
        (args.archive / "verify.md").write_text(report, encoding="utf-8", newline="\n")
        print(report)
        return 1 if any(r.status == "의심" for r in results) else 0

    policy = load_policy(args.config)
    if args.cmd == "download":
        from .download import AuthError, run_download

        try:
            stats = asyncio.run(run_download(args.profile, args.archive, set(args.room or ()), policy, args.limit_rooms, args.dry_run, args.headed,
                                  delay=args.delay, max_items=args.max_items, max_gb=args.max_gb, workers=args.workers, full=args.full))
        except AuthError as exc:
            print(f"중단: {exc}", file=sys.stderr)
            return 2
        print(f"{'받을 항목' if args.dry_run else '받음'} {stats.downloaded}개 ({stats.bytes / 1e6:.1f} MB), 이미 있어 건너뜀 {stats.skipped}, 목록 크기와 달라 표시함 {stats.size_differs}, 실패 {len(stats.failed)}")
        print(f"방×종류: 변경 없음 {stats.rooms_unchanged}, 새 항목만 확인 {stats.rooms_quick}, 전체 점검 {stats.rooms_full}")
        if stats.stopped:
            print("멈춤:", stats.stopped)
        for line in stats.failed[:30]:
            print("  실패:", line)
        return 1 if stats.failed or stats.rate_limited else 0

    walk = None
    unread = None
    retry = None
    exit_code = 0
    if args.cmd == "run":
        want_unread = args.read_unread or args.only_unread
        print(NOTICE)
        if want_unread or args.retry_failed:
            print(NOTICE_UNREAD)
        if not args.yes and input("진행하려면 y를 입력: ").strip().lower() != "y":
            print("취소했습니다.")
            return 1
        from .ui import UiError, read_unread_and_export, retry_and_export, walk_and_export  # Windows 전용 의존성은 순회할 때만 불러온다
        from .walk_policy import StopRule, covered_through, decide_stop_before, load_state, record_failures, record_pass

        since = datetime.fromisoformat(args.since) if args.since else None
        started_at = datetime.now().replace(microsecond=0)
        state = load_state(args.archive)
        stop_before = decide_stop_before(args.full, since, covered_through(state))
        seconds = args.max_minutes * 60 if args.max_minutes else None
        try:
            if args.retry_failed:
                todo = [t for t in state.get("failed", []) if not t.startswith(("행 ", "(")) ]
                print(f"실패한 방 {len(todo)}개를 이름으로 검색해 다시 내보냅니다.")
                retry = retry_and_export(args.archive / "_inbox", todo)
                print(f"재시도: 내보냄 {len(retry.exported)}, 못 찾음 {len(retry.not_found)}, 저장 실패 {len(retry.failed)}"
                      f"{', 중단: ' + retry.aborted if retry.aborted else ''}")
                if retry.not_found:
                    print("못 찾음(검색 결과가 없거나 다른 방):", ", ".join(retry.not_found))
                if retry.aborted:
                    exit_code = 2
            if not args.only_unread and not args.retry_failed:
                if stop_before is None:
                    print("목록 끝까지 처리합니다(전체 백업 또는 첫 순회).")
                else:
                    print(f"마지막 메시지가 {stop_before:%Y-%m-%d %H:%M} 이전인 방이 연달아 나오면 멈춥니다.")
                walk = walk_and_export(args.archive / "_inbox", args.limit, max_seconds=seconds,
                                       stop_rule=StopRule(stop_before, policy.pinned_rows))
                reason = "목록 끝" if walk.finished else "기준 시각 이전의 방이 연달아 나옴" if walk.stopped_by_rule else \
                    walk.aborted or "제한(--limit/--max-minutes)"
                print(
                    f"순회: {walk.rows}행, 내보냄 {len(walk.exported)}, 안읽음 건너뜀 {walk.skipped_unread}, "
                    f"내보내기 실패 {len(walk.export_failures)}, 멈춘 이유: {reason}"
                )
                if walk.aborted:
                    exit_code = 2
                if record_pass(args.archive, state, started_at, walk.finished or walk.stopped_by_rule, args.full, since):
                    print(f"기준 시각을 {started_at:%Y-%m-%d %H:%M}로 갱신했습니다.")
                if walk.skipped_unread:
                    print(f"안읽은 방 {walk.skipped_unread}개는 건너뛰었습니다. 읽어도 된다면 `run --only-unread`로 따로 읽을 수 있습니다.")
            if want_unread:
                unread = read_unread_and_export(args.archive / "_inbox", max_seconds=seconds)
                print(f"안읽음: 내보냄 {len(unread.exported)}, 실패 {len(unread.export_failures)}, 반복 {unread.rounds}회, "
                      f"{'안읽음 탭이 비었습니다' if unread.emptied else '중단: ' + unread.aborted}")
                if not unread.emptied:
                    exit_code = 2
        except UiError as exc:
            print(f"중단: {exc}", file=sys.stderr)
            return 2

    report = process_inbox(args.archive, args.cloud, policy)
    print(report.markdown())
    if walk is not None or unread is not None or retry is not None:
        from .walk_policy import record_failures

        failed = (walk.export_failures if walk else []) + (unread.export_failures if unread else []) +             (retry.not_found + retry.failed if retry else [])
        saved_titles = {t for _, t, *_ in report.saved} | {t for t, _ in report.local}
        remaining = record_failures(args.archive, failed, saved_titles)
        if remaining:
            print(f"내보내기 실패(누적 {len(remaining)}개, archive/walk_state.json의 failed):", ", ".join(remaining))
    if walk is not None:
        if not walk.exported and not walk.stopped_by_rule and not exit_code:
            return 3  # 거의 아무것도 처리하지 못했다
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
