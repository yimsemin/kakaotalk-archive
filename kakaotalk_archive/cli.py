"""명령줄: snapshot(톡클라우드 수집) / run(순회+저장) / process(받아 둔 내보내기만 저장)."""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from .pipeline import load_policy, process_inbox

NOTICE = """\
실행 전 확인
- 이 도구는 방을 하나씩 열어 대화를 내보냅니다. 연 방은 읽음 처리되어 상대에게 읽음으로 보일 수 있습니다.
- 안읽음 방은 열지 않고 건너뜁니다.
- 카카오톡 PC가 로그인되어 '채팅' 탭의 '전체'가 보이는 상태여야 합니다.
- 실행 중에는 마우스와 키보드를 건드리지 마세요. 절전이 꺼져 있어야 합니다.
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kakaotalk_archive")
    ap.add_argument("--archive", type=Path, default=Path("archive"), help="백업 폴더 (기본 archive)")
    ap.add_argument("--config", type=Path, default=Path("config.local.toml"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="목록을 순회해 내보낸 뒤 저장한다")
    run.add_argument("--cloud", type=Path, required=True, help="톡클라우드 스냅샷 JSON")
    run.add_argument("--limit", type=int, help="처리할 최대 행 수(시험용)")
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
    if args.cmd == "run":
        print(NOTICE)
        if not args.yes and input("진행하려면 y를 입력: ").strip().lower() != "y":
            print("취소했습니다.")
            return 1
        from .ui import UiError, walk_and_export  # Windows 전용 의존성은 순회할 때만 불러온다

        try:
            walk = walk_and_export(args.archive / "_inbox", args.limit, max_seconds=args.max_minutes * 60 if args.max_minutes else None)
        except UiError as exc:
            print(f"중단: {exc}", file=sys.stderr)
            return 2
        print(
            f"순회: {walk.rows}행, 내보냄 {len(walk.exported)}, 안읽음 건너뜀 {walk.skipped_unread}, "
            f"내보내기 실패 {len(walk.export_failures)}, 끝까지 도달 {'예' if walk.finished else '아니오'}"
        )

    report = process_inbox(args.archive, args.cloud, policy)
    print(report.markdown())
    if walk is not None:
        if walk.export_failures:
            print("내보내기 실패:", ", ".join(walk.export_failures))
        if not walk.exported:
            return 3  # 거의 아무것도 처리하지 못했다
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
