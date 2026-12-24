"""명령줄: snapshot(톡클라우드 수집) / download(첨부 받기) / suggest(정리 후보) / cleanup(휴지통 정리) / run(내보내기+저장) / process(받아 둔 내보내기만 저장) / verify(검증) / status(상태 조회) / search(대화 검색) / refresh(목록 수집→내보내기→첨부 받기→검증을 한 번에) / dashboard(웹 대시보드) / desktop(분리 데스크톱, 시험 중) / folder(백업 폴더 보기·바꾸기)."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

from .cleanup import CLEANUP_KINDS as KINDS
from .cloud import CloudError
from .config import ConfigError, Policy, load_policy
from .control import STOP_KEY, RunControl
from .location import KEEP, MOVE, archive_path, configured_path, move_backup, plan_change, size_text, use_folder
from .runner import EXIT_OK, EXIT_PROBLEM, EXIT_STOPPED, RunOptions, run_backup, save_inbox

NOTICE = """\
실행 전 확인
- 이 도구는 방을 하나씩 열어 대화를 내보냅니다. 연 방은 읽음 처리되어 상대에게 읽음으로 보일 수 있습니다.
- 기본 실행에서는 안읽음 방을 건너뛰고 끝에 개수를 보고합니다.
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
HEADED_HELP = "Chrome 창을 엽니다. 창이 열리면 로그인하세요"
SUGGEST_ROOMS = 30  # suggest가 화면에 보여 주는 방 수


def _date(text: str) -> datetime:
    try:
        return datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"날짜는 YYYY-MM-DD 형식이어야 합니다: {text}") from None


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="kakaotalk_archive")
    ap.add_argument("--archive", type=Path, help="이번 실행에만 쓸 백업 폴더 (기본: 설정의 [archive] path, 없으면 archive)")
    ap.add_argument("--config", type=Path, default=Path("config.local.toml"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="목록의 방을 차례로 열어 내보낸 뒤 저장한다")
    run.add_argument("--cloud", type=Path, help=CLOUD_HELP)
    run.add_argument("--limit", type=int, help="처리할 최대 방 수(시험용)")
    run.add_argument("--full", action="store_true", help="전체 백업: 지난 기준 시각과 상관없이 목록 끝까지 모든 방을 처리한다")
    run.add_argument("--since", help="이 날짜(YYYY-MM-DD)까지만 내려간다. 마지막 메시지가 그보다 오래된 방이 연달아 나오면 멈춘다")
    run.add_argument("--read-unread", action="store_true", help="목록을 처리한 뒤, 안읽음 탭을 위에서부터 읽어 백업한다(읽음 처리됨. 사용자 승인 필요)")
    run.add_argument("--only-unread", action="store_true", help="안읽은 방만 읽어 백업한다(읽음 처리됨. 사용자 승인 필요)")
    run.add_argument("--max-minutes", type=float, help="이 시간(분)이 지나면 처리 중이던 방까지 마치고 멈춘다")
    run.add_argument("--inbox-only", action="store_true", help="내보내기만 하고 백업은 갱신하지 않는다(내보낸 파일은 <archive>/_inbox에 남고, 다음 run·process 때 저장된다)")
    run.add_argument("--debug", action="store_true", help="디버그 모드: 중단되거나 선택 표시가 없을 때의 화면을 logs/에 저장한다(채팅 목록이 보임)")
    run.add_argument("--yes", action="store_true", help="확인 질문 없이 진행")
    run.add_argument("--inside-desktop", action="store_true", help=argparse.SUPPRESS)  # `desktop --run`이 분리 데스크톱 안에서 쓴다
    snap = sub.add_parser("snapshot", help="톡클라우드에서 방 목록·첨부 파일명 스냅샷을 모은다")
    snap.add_argument("--out", type=Path, help="저장 위치 (기본 <archive>/cloud_snapshot.json)")
    snap.add_argument("--profile", type=Path, default=Path(".browser-profile"))
    snap.add_argument("--limit", type=int, help="파일명을 모을 최대 방 수(시험용)")
    snap.add_argument("--headed", action="store_true", help=HEADED_HELP)
    dl = sub.add_parser("download", help="톡클라우드의 첨부(파일·사진·동영상)를 방 폴더로 받는다(읽기 전용)")
    dl.add_argument("--profile", type=Path, default=Path(".browser-profile"))
    dl.add_argument("--room", action="append", help="이 방 ID만 받는다(여러 번 지정 가능)")
    dl.add_argument("--limit-rooms", type=int, help="받을 최대 방 수(시험용)")
    dl.add_argument("--full", action="store_true", help="전체 확인: 방이 바뀌지 않았어도 모든 항목을 조회해 빠진 것·크기가 다른 것을 받는다")
    dl.add_argument("--dry-run", action="store_true", help="받지 않고 개수·용량만 센다")
    dl.add_argument("--headed", action="store_true", help=HEADED_HELP)
    dl.add_argument("--delay", type=float, default=0.5, help="작업자마다 요청 전 기본 대기(초, 기본 0.5. 실제는 0.5~1.5배로 흔들림, 429를 만나면 늘어남)")
    dl.add_argument("--workers", type=int, default=5, choices=range(1, 6), help="동시에 받는 항목 수(기본 5, 최대 5)")
    dl.add_argument("--max-items", type=int, default=0, help="이번 실행에서 받을 최대 항목 수(0=제한 없음)")
    dl.add_argument("--max-gb", type=float, default=0, help="이번 실행에서 받을 최대 용량(GB, 0=제한 없음)")
    dl.add_argument("--progress", action="store_true", help=argparse.SUPPRESS)
    ver = sub.add_parser("verify", help="백업을 검증해 일치/의심/판정 불가를 보고한다(읽기 전용)")
    ver.add_argument("--hash", action="store_true", help="받은 파일의 SHA-256을 다시 계산한다(오래 걸림)")
    sug = sub.add_parser("suggest", help="휴지통으로 옮길 후보를 방별 용량으로 보여 주고 목록 CSV를 만든다(톡클라우드에 접속하지 않음)")
    sug.add_argument("--room", action="append", help="이 방 ID만 본다(여러 번 지정 가능)")
    sug.add_argument("--kind", choices=tuple(KINDS), default="all", help="볼 종류(기본 all)")
    sug.add_argument("--older-than", type=_date, metavar="YYYY-MM-DD", help="이 날짜보다 먼저 올라온 항목만")
    sug.add_argument("--min-mb", type=float, default=0, help="이 크기(MB) 이상인 항목만")
    sug.add_argument("--out", type=Path, help="후보를 cleanup --list에 쓸 CSV로 저장한다(이미 있는 파일은 덮어쓰지 않음)")
    clean = sub.add_parser("cleanup", help="이 PC에 백업이 확인된 톡클라우드 항목을 지정한 방이나 목록에서 휴지통으로 옮긴다(기본 dry-run)")
    target = clean.add_mutually_exclusive_group(required=True)
    target.add_argument("--room", help="정리할 방 ID(설정의 [cleanup] allow에 있어야 함)")
    target.add_argument("--list", type=Path, help="정리할 항목 목록 CSV(열: 방 ID, 백업 파일명). 목록의 방은 모두 [cleanup] allow에 있어야 함")
    clean.add_argument("--kind", choices=tuple(KINDS), default="all", help="정리할 종류(기본 all)")
    clean.add_argument("--limit", type=int, default=0, help="후보를 오래된 순으로 이 개수까지만(시험용, 0=제한 없음)")
    clean.add_argument("--older-than", type=_date, metavar="YYYY-MM-DD", help="이 날짜보다 먼저 올라온 항목만(--room과 함께)")
    clean.add_argument("--min-mb", type=float, default=0, help="이 크기(MB) 이상인 항목만(--room과 함께)")
    clean.add_argument("--approve", metavar="토큰", help="dry-run이 보여 준 승인 토큰. 있어야만 실제로 휴지통으로 옮긴다")
    clean.add_argument("--profile", type=Path, default=Path(".browser-profile"))
    clean.add_argument("--headed", action="store_true", help=HEADED_HELP)
    proc = sub.add_parser("process", help="archive/_inbox의 내보내기를 매칭·저장한다")
    proc.add_argument("--cloud", type=Path, help=CLOUD_HELP)
    folder = sub.add_parser("folder", help="백업 폴더를 보거나 바꾼다")
    folder.add_argument("path", type=Path, nargs="?", help="새 백업 폴더(전체 경로). 없으면 지금 폴더를 보여 준다")
    how = folder.add_mutually_exclusive_group()
    how.add_argument("--move", dest="how", action="store_const", const=MOVE, help="지금 백업을 새 폴더로 옮긴다")
    how.add_argument("--keep", dest="how", action="store_const", const=KEEP, help="파일은 옮기지 않고 위치만 바꾼다")
    stat = sub.add_parser("status", help="백업의 최신 정도와 사용자가 해야 할 일을 보여 준다(접속하지 않음, 읽기 전용)")
    stat.add_argument("--json", action="store_true", help="한 줄 JSON으로 출력한다(규격: docs/agent-interface.md)")
    stat.add_argument("--schema", type=int, help="받을 규격 번호(기본: 가장 새 번호). 지원하지 않는 번호면 종료 코드 2")
    find = sub.add_parser("search", help="저장한 대화에서 낱말을 찾아 최근 순으로 보여 준다(접속하지 않음, 읽기 전용)")
    find.add_argument("words", nargs="+", help="찾을 말. 여러 개면 한 메시지에 모두 있는 것만 찾는다")
    find.add_argument("--room", help="이 방만 찾는다(방 ID, 또는 방 이름의 일부)")
    find.add_argument("--sender", help="이 사람이 보낸 메시지만 찾는다(이름의 일부)")
    find.add_argument("--since", type=_date, metavar="YYYY-MM-DD", help="이 날짜부터")
    find.add_argument("--until", type=_date, metavar="YYYY-MM-DD", help="이 날짜까지")
    find.add_argument("--limit", type=int, default=50, help="보여 줄 최대 메시지 수(기본 50, 0=제한 없음)")
    ref = sub.add_parser("refresh", help="목록 수집→대화 내보내기→(full은 첨부 받기)→검증을 한 번에 실행한다(에이전트·스크립트용, Windows 전용)")
    ref.add_argument("--mode", choices=("text", "files", "full"), default="text", help="무엇을 백업할까. text: 대화만 / files: 파일(첨부)만 / full: 대화와 파일. 모두 지난번에 백업한 곳 이후의 새 것만 가져온다")
    ref.add_argument("--read-unread", action="store_true", help="안읽은 방도 열어서 백업한다(읽음 처리됨). 없으면 안읽은 방은 열지 않는다")
    ref.add_argument("--method", choices=("auto", "desktop", "direct"), default="auto", help="내보내기 방식. auto: 분리 데스크톱을 쓸 수 있으면 그 안에서, 아니면 이 화면에서(마우스·키보드 점유)")
    ref.add_argument("--profile", type=Path, default=Path(".browser-profile"))
    ref.add_argument("--yes", action="store_true", help="시작 전 확인 질문 없이 진행(동의가 필요한 주의는 사용자에게 미리 받아야 한다)")
    ref.add_argument("--json", action="store_true", help="진행 문구는 표준 오류로 내고, 끝나면 status --json과 같은 한 줄 JSON을 표준 출력으로 낸다")
    desk = sub.add_parser("desktop", help="분리 데스크톱을 열고 안에서 카카오톡과 대시보드를 켠다(시험 중, Windows 전용)")
    desk.add_argument("--run", action="store_true", help="대시보드 대신 안에서 백업(run)을 실행하고, 끝나면 분리 데스크톱을 끝내 run의 종료 코드를 돌려준다. run 옵션은 -- 뒤에 쓴다")
    desk.add_argument("run_args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    dash = sub.add_parser("dashboard", help="웹 대시보드를 연다(이 창이 켜져 있는 동안만 동작하고, 창을 닫으면 꺼진다)")
    dash.add_argument("--port", type=int, default=8765, help="시작할 포트(사용 중이면 다음 번호, 기본 8765)")
    dash.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않는다")
    dash.add_argument("--inside-desktop", action="store_true", help=argparse.SUPPRESS)  # 분리 데스크톱이 안에서 켤 때 쓴다
    dash.add_argument("--edge", action="store_true", help=argparse.SUPPRESS)  # 위와 함께: 대시보드를 Edge로 연다
    return ap


def _cloud_path(args) -> Path:
    return args.cloud or args.archive / "cloud_snapshot.json"  # run·process의 --cloud


def _snapshot(args) -> int:
    from .cloud import collect_snapshot  # Playwright는 이 명령에서만 불러온다

    out = args.out or args.archive / "cloud_snapshot.json"
    snapshot = asyncio.run(collect_snapshot(args.profile, out, args.limit, headed=args.headed))
    print(f"저장: {out} (방 {len(snapshot['rooms'])}개, 전체 수집 {'예' if snapshot['complete'] else '아니오(시험용)'})")
    return EXIT_OK


def _status(args) -> int:
    from .agent_status import collect_agent_status

    from .agent_status import SUPPORTED_SCHEMAS

    if args.schema is not None and args.schema not in SUPPORTED_SCHEMAS:
        raise ConfigError(f"지원하지 않는 규격 번호입니다: {args.schema} (지원: {', '.join(map(str, SUPPORTED_SCHEMAS))})")
    status = collect_agent_status(args.archive, args.config)
    if args.json:
        print(json.dumps(status, ensure_ascii=False))
        return EXIT_OK
    print(f"백업 폴더: {status['archive_dir']}")
    print(f"대화 확인 기준 시각: {status['last_success_at'] or '없음'}")
    for item in status["needs_user"]:
        print(f"확인 필요: {item['message']}")
    return EXIT_OK


def _search(args) -> int:
    from .search import search

    hits = search(args.archive, args.words, args.room, args.sender, args.since, args.until)
    if not hits:
        print("찾은 메시지가 없습니다.")
        return EXIT_OK
    shown = hits[:args.limit] if args.limit > 0 else hits
    print(f"찾은 메시지 {len(hits)}개" + (f" 중 최근 {len(shown)}개" if len(shown) < len(hits) else ""))
    path = None
    for hit in shown:
        if hit.path != path:
            path = hit.path
            print(f"\n{hit.title} — {path}")
        print(f"  {hit.at:%Y-%m-%d %H:%M} {hit.sender}: " + hit.text.replace("\n", "\n    "))
    return EXIT_OK


def _verify(args) -> int:
    from .jsonio import write_json, write_text
    from .verify import SUMMARY_FILE, SUSPECT, markdown, summary, summary_line, suspect_rooms, verify_archive

    report = markdown(results := verify_archive(args.archive, args.hash), args.hash)
    write_text(args.archive / "verify.md", report)
    suspects = suspect_rooms(results)
    write_json(args.archive / SUMMARY_FILE, summary(results) | ({"suspectRooms": suspects} if suspects else {}))
    print(summary_line(results) + f"\n자세한 내용: {args.archive / 'verify.md'}")  # 방별 내용은 파일에만 쓴다
    return EXIT_PROBLEM if any(r.status == SUSPECT for r in results) else EXIT_OK


def _download(args, policy: Policy) -> int:
    from .download import run_download

    control = RunControl(args.archive, "download", poll_key=False) if args.progress else None
    try:
        stats = asyncio.run(run_download(args.profile, args.archive, set(args.room or ()), policy, args.limit_rooms, args.dry_run, args.headed,
                                         delay=args.delay, max_items=args.max_items, max_gb=args.max_gb, workers=args.workers,
                                         full=args.full, progress=control.update if control else None))
    except CloudError:
        if control:
            control.finish(EXIT_STOPPED)
        raise
    print(f"{'받을 항목' if args.dry_run else '받음'} {stats.downloaded}개 ({stats.bytes / 1e6:.1f} MB), 이미 있어 건너뜀 {stats.skipped}, 목록 크기와 달라 표시함 {stats.size_differs}, 실패 {len(stats.failed)}")
    print(f"방×종류: 변경 없음 {stats.rooms_unchanged}, 새 항목만 확인 {stats.rooms_quick}, 전체 확인 {stats.rooms_full}")
    if stats.stopped:
        print("멈춤:", stats.stopped)
    for line in stats.failed[:30]:
        print("  실패:", line)
    code = EXIT_PROBLEM if stats.failed or stats.rate_limited else EXIT_OK
    if control:
        control.finish(code)
    return code


def _suggest(args) -> int:
    from .cleanup import room_totals, suggest, write_list

    items = suggest(args.archive, KINDS[args.kind], set(args.room or ()), args.older_than, int(args.min_mb * 1e6))
    rooms = room_totals(items)
    print(f"후보 {len(items)}개, {sum(s.size for s in items) / 1e9:.2f} GB, 방 {len(rooms)}개 (이 PC의 백업 기록 기준)")
    for room_id, title, count, size in rooms[:SUGGEST_ROOMS]:
        print(f"  {size / 1e9:8.2f} GB  {count:6}개  {room_id}  {title}")
    if len(rooms) > SUGGEST_ROOMS:
        print(f"  … 그 밖의 방 {len(rooms) - SUGGEST_ROOMS}개")
    if args.out and items:
        write_list(args.out, items)
        print(f"목록 저장: {args.out}\n옮기지 않을 줄을 지우고, 남은 방을 설정의 [cleanup] allow에 넣은 뒤 cleanup --list로 실행하세요")
    print("휴지통으로 옮긴 파일은 영구 삭제해야 톡클라우드 사용 용량이 줄어듭니다")
    return EXIT_OK


def _cleanup(args, policy: Policy) -> int:
    from .cleanup import run_cleanup, run_cleanup_list  # Playwright는 승인 후 실행에서만 쓰인다

    kinds = KINDS[args.kind]
    if args.list:
        if args.older_than or args.min_mb:
            raise CloudError("--older-than·--min-mb는 --room과 함께 씁니다. 목록은 CSV에서 줄을 지워 거르세요")
        result = asyncio.run(run_cleanup_list(args.profile, args.archive, args.list, policy, kinds, args.limit, args.approve, args.headed))
    else:
        result = asyncio.run(run_cleanup(args.profile, args.archive, args.room, policy, kinds, args.limit, args.approve, args.headed,
                                         older_than=args.older_than, min_bytes=int(args.min_mb * 1e6)))
    skipped = [line for plan in (result if args.list else [result]) for line in plan.skipped]
    for line in skipped[:30]:
        print("  후보 제외:", line)
    return EXIT_OK


def _folder(args) -> int:
    if args.path is None:
        print(f"백업 폴더: {configured_path(args.config).resolve()}")
        return EXIT_OK
    plan = plan_change(args.config, args.path)
    if args.how == MOVE:
        move_backup(args.config, plan)
    elif args.how == KEEP or not plan.files:
        use_folder(args.config, plan)
        print(f"백업 폴더: {plan.target}")
    else:
        choice = f"옮길 수 없습니다: {plan.move_blocked}" if plan.move_blocked else "옮기려면 --move" if plan.can_move else "그 폴더에는 이미 백업이 있습니다"
        print(f"지금 백업(파일 {plan.files:,}개, {size_text(plan.size)}): {plan.current}\n새 폴더: {plan.target}\n"
              f"{choice}. 파일은 그대로 두고 위치만 바꾸려면 --keep을 붙이세요.")
        return EXIT_PROBLEM
    if plan.warning:
        print(f"주의: {plan.warning}")
    return EXIT_OK


def _confirm(args, opts: RunOptions) -> bool:
    if args.yes:  # 안내는 확인을 받을 때만 보인다(대시보드는 화면에서 이미 확인함)
        return True
    print(NOTICE.format(stop_key=STOP_KEY))
    if opts.wants_unread:
        print(NOTICE_UNREAD)
    print(opts.settings_line())
    return input("진행하려면 y를 입력: ").strip().lower() == "y"


def _run(args, policy: Policy) -> int:
    if args.inside_desktop:  # 분리 데스크톱 안: 카카오톡을 켜고 준비되기를 기다린 뒤 시작한다
        from .dashboard import _set_window_title
        from .desktop import start_kakaotalk, wait_kakaotalk_inside

        _set_window_title("카카오톡 백업 진행 중 - 닫지 마세요")
        start_kakaotalk()
        wait_kakaotalk_inside()
        try:
            return _run_confirmed(args, policy)
        finally:
            _set_window_title("카카오톡 백업 끝 - 닫아도 됩니다")
    return _run_confirmed(args, policy)


def _run_confirmed(args, policy: Policy) -> int:
    opts = RunOptions.from_args(args, _cloud_path(args))
    if not _confirm(args, opts):
        print("취소했습니다.")
        return EXIT_PROBLEM
    return run_backup(opts, policy, echo_settings=args.yes)


def _dashboard(args) -> int:
    from .dashboard import serve

    browse = None
    if args.inside_desktop:
        from .desktop import browser_opener, start_kakaotalk

        start_kakaotalk()
        browse = browser_opener(args.edge)
    return serve(args.archive, args.config, args.port, open_browser=not args.no_browser, browse=browse)


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        if args.cmd == "folder":
            return _folder(args)
        if args.cmd == "desktop":
            from .desktop import job_arguments, open_desktop

            if args.run:
                if args.archive is None:
                    args.archive = archive_path(args.config)
                args.archive.mkdir(parents=True, exist_ok=True)
                try:
                    job = job_arguments(args.run_args)
                except ValueError as exc:
                    raise ConfigError(str(exc)) from exc
                return open_desktop(job, args.archive)
            if args.run_args:
                raise ConfigError("run 옵션은 desktop --run과 함께 씁니다")
            return open_desktop()
        if args.cmd == "dashboard":
            return _dashboard(args)  # 백업 폴더를 찾지 못해도 켜서 화면에서 알리고 다시 고르게 한다
        if args.archive is None:
            args.archive = archive_path(args.config)
        if args.cmd == "status":
            return _status(args)
        if args.cmd == "refresh":
            from .refresh import refresh_command

            return refresh_command(args, args.config)
        if args.cmd == "snapshot":
            return _snapshot(args)
        if args.cmd == "verify":
            return _verify(args)
        if args.cmd == "search":
            return _search(args)
        if args.cmd == "suggest":
            return _suggest(args)
        policy = load_policy(args.config)
        if args.cmd == "download":
            return _download(args, policy)
        if args.cmd == "cleanup":
            return _cleanup(args, policy)
        if args.cmd == "run":
            return _run(args, policy)
        save_inbox(args.archive, _cloud_path(args), policy)
        return EXIT_OK
    except (CloudError, ConfigError) as exc:
        print(f"중단: {exc}", file=sys.stderr)
        return EXIT_STOPPED


if __name__ == "__main__":
    raise SystemExit(main())
