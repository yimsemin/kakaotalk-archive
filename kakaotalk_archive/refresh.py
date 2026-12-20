"""`refresh`: 목록 수집 → 대화 내보내기 → 첨부 받기 → 검증을 한 명령으로 잇는다(에이전트·스크립트용).

사용자가 해야 하는 행동(톡클라우드 로그인, 분리 데스크톱의 Enter·Windows 암호)은 작업 맨 앞 몇 분 안에 몰려 있다.
단계는 직렬로 실행해 같은 백업 파일을 동시에 쓰지 않는다. 규격은 docs/agent-interface.md.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from contextlib import AsyncExitStack
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path

from .joblog import JobRecorder
from .runner import EXIT_NOTHING_DONE, EXIT_OK, EXIT_PROBLEM, EXIT_STOPPED

MODES = ("text", "files", "full")  # 대화만 / 파일만 / 대화와 파일. 모두 지난번에 백업한 곳 이후의 새 것만 가져온다
METHODS = ("auto", "desktop", "direct")
SNAPSHOT_MAX_AGE = 24 * 3600  # text 모드는 이보다 새로운 스냅샷이 있으면 다시 수집하지 않는다(초)
HEARTBEAT = 30  # 작업 기록을 갱신하는 간격(초). status가 멈춘 기록을 구분하는 데 쓴다
LABELS = {"snapshot": "톡클라우드 목록 수집", "run": "카카오톡 대화 내보내기·저장", "save": "내보낸 대화 저장", "download": "첨부 받기", "verify": "백업 검증"}
NEW_CONSOLE = 0x10  # CREATE_NEW_CONSOLE: 분리 데스크톱의 Enter 확인을 받을 검은 창


def precautions(method: str, mode: str = "full", read_unread: bool = False) -> list[dict]:
    """사용자가 알아야 할 것(짧은 한 문장). consent가 참인 항목은 시작 전에 사용자의 동의를 받아야 한다.
    step: before(시작 전) | start(시작 직후) | run(내보내는 중). 대화를 내보내지 않는 모드(files)에는 내보내기 주의가 없다."""
    items = [{"step": "start", "consent": False, "message": "Chrome 창이 열리면 톡클라우드에 로그인하세요."}]
    if mode == "files":
        return items
    if read_unread:
        items.append({"step": "run", "consent": True, "message": "안읽은 방도 열어서 읽음 처리됩니다."})
    if method == "desktop":
        items += [
            {"step": "start", "consent": True, "message": "이 화면의 카카오톡이 로그아웃됩니다."},
            {"step": "start", "consent": False, "message": "검은 창에서 Enter를 누르고, 분리 데스크톱 창에서 Windows 암호를 입력하세요."},
            {"step": "run", "consent": False, "message": "분리 데스크톱 창을 닫거나 최소화하지 마세요."},
        ]
    else:
        items += [
            {"step": "before", "consent": False, "message": "카카오톡 PC를 로그인해 두고 대화방 창은 모두 닫아 주세요."},
            {"step": "run", "consent": True, "message": "대화를 백업하는 동안 컴퓨터를 사용할 수 없습니다."},
            {"step": "run", "consent": False, "message": "멈추려면 F9를 누르세요."},
        ]
    return items


def choose_method(requested: str) -> str:
    """auto는 분리 데스크톱을 쓸 수 있을 때만 desktop, 아니면 direct."""
    if requested != "auto":
        return requested
    if sys.platform != "win32":
        return "direct"
    try:
        from .dashboard import _in_remote_session
        from .desktop import _child_state, _is_mine, preflight

        enabled, child = _child_state()
        return "direct" if preflight(enabled, child, _in_remote_session(), _is_mine(child))[0] == "stop" else "desktop"
    except Exception:  # 판정하지 못하면 기존 화면 방식으로
        return "direct"


@dataclass
class RefreshOptions:
    archive: Path
    config: Path
    profile: Path
    mode: str = "text"
    method: str = "direct"
    read_unread: bool = False  # 안읽은 방도 열어서 백업(읽음 처리됨)


def final_code(codes: dict[str, int]) -> int:
    """단계별 종료 코드 → refresh의 종료 코드. 중단(2)이 있으면 2, 아니면 3(거의 못 내보냄) > 1(일부 실패) > 0. 검증의 의심(1)은 상시 상태라 세지 않는다."""
    counted = {k: v for k, v in codes.items() if not (k == "verify" and v == EXIT_PROBLEM)}
    if EXIT_STOPPED in counted.values():
        return EXIT_STOPPED
    for code in (EXIT_NOTHING_DONE, EXIT_PROBLEM):
        if code in counted.values():
            return code
    return EXIT_OK


class Refresh:
    def __init__(self, opts: RefreshOptions, rec: JobRecorder) -> None:
        self.opts, self.rec = opts, rec
        self.codes: dict[str, int] = {}
        self.chrome = AsyncExitStack()
        self.session = None
        self.cancelled = False
        self.desktop_proc = None
        self.parallel = False

    # ---- 단계 ----
    def plan(self) -> list[str]:
        snapshot = self.opts.archive / "cloud_snapshot.json"
        fresh = snapshot.exists() and time.time() - snapshot.stat().st_mtime < SNAPSHOT_MAX_AGE
        mode = self.opts.mode
        stages = ["snapshot"] if mode != "text" or not fresh else []
        run = ["run"] if mode != "files" else []
        # 분리 데스크톱 방식은 톡클라우드 목록 수집(Chrome 로그인)과 대화 내보내기를 동시에 한다. 내보내기는 백업에 쓰지 않고(_inbox에만 두고),
        # 목록 수집이 끝난 뒤 그 목록으로 방을 확인해 저장한다. 이 화면 방식은 내보내는 동안 마우스·키보드를 쓰므로 직렬이다
        self.parallel = self.opts.method == "desktop" and "snapshot" in stages and bool(run)
        return stages + run + (["save"] if self.parallel else []) + (["download"] if mode != "text" else []) + ["verify"]

    async def _login(self) -> None:
        from .cloud import open_session

        self.rec.wait("cloud_login", "login", "Chrome 창에서 톡클라우드에 로그인하세요(로그인되어 있으면 그대로 두면 됩니다). 최대 5분 기다립니다.")
        try:
            self.session = await self.chrome.enter_async_context(open_session(self.opts.profile, True, self.rec.log))
        finally:
            self.rec.clear_wait("cloud_login")

    async def _snapshot(self) -> int:
        from .cloud import collect_snapshot

        await self._login()
        out = self.opts.archive / "cloud_snapshot.json"
        snapshot = await collect_snapshot(self.opts.profile, out, log=self.rec.log, headed=True, session=self.session)
        self.rec.log(f"저장: 방 {len(snapshot['rooms'])}개")
        return EXIT_OK

    async def _run(self) -> int:
        base = [sys.executable, "-m", "kakaotalk_archive", "--archive", str(self.opts.archive), "--config", str(self.opts.config)]
        extra = ["--read-unread"] if self.opts.read_unread else []
        if self.opts.method == "desktop":
            # Enter·암호 대기는 desktop --run이 기록하고(desktop_job.json) status가 needs_user로 보여 준다. 입력이 끝나면 저절로 사라진다
            code = await self._run_desktop(base + ["desktop", "--run", "--"] + (["--inbox-only"] if self.parallel else []) + extra)
        else:
            code = await self._spawn(base + ["run", "--yes"] + extra)
        return code

    async def _run_desktop(self, argv: list[str]) -> int:
        """분리 데스크톱을 열어 run을 돌린다. run이 끝나는 즉시(분리 데스크톱이 로그오프되기를 기다리지 않고) 그 종료 코드를 돌려준다."""
        from .desktop import job_result
        from .jsonio import read_json

        since = datetime.now().astimezone()
        proc = self.desktop_proc = await asyncio.create_subprocess_exec(*argv, creationflags=NEW_CONSOLE)
        while True:
            try:
                return await asyncio.wait_for(asyncio.shield(proc.wait()), 5)
            except asyncio.TimeoutError:
                state, code = job_result(read_json(self.opts.archive / "progress.json"), since)
                if state == "finished":
                    return code

    async def _save(self) -> int:
        """동시에 내보낸 대화(_inbox)를 방금 모은 톡클라우드 목록으로 확인해 백업에 저장한다."""
        return await self._spawn([sys.executable, "-m", "kakaotalk_archive", "--archive", str(self.opts.archive), "--config", str(self.opts.config), "process"])

    async def _download(self) -> int:
        from .cloud import CloudError
        from .config import load_policy
        from .control import RunControl
        from .download import run_download

        if self.session is None:
            await self._login()
        control = RunControl(self.opts.archive, "download", poll_key=False)
        try:
            stats = await run_download(self.opts.profile, self.opts.archive, None, load_policy(self.opts.config), None, False, True,
                                       log=self.rec.log, progress=control.update, session=self.session)
        except CloudError:
            control.finish(EXIT_STOPPED)
            raise
        code = EXIT_PROBLEM if stats.failed or stats.rate_limited else EXIT_OK
        control.finish(code)
        self.rec.log(f"받음 {stats.downloaded}개, 실패 {len(stats.failed)}")
        return code

    async def _verify(self) -> int:
        return await self._spawn([sys.executable, "-m", "kakaotalk_archive", "--archive", str(self.opts.archive), "verify"])

    async def _spawn(self, argv: list[str], new_console: bool = False) -> int:
        """하위 명령을 실행하고 종료 코드를 돌려준다. 새 콘솔로 연 것은 출력을 읽지 않는다(검은 창이 사용자에게 보인다)."""
        if new_console:
            proc = await asyncio.create_subprocess_exec(*argv, creationflags=NEW_CONSOLE)
            return await proc.wait()
        proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            async for line in proc.stdout:
                text = line.decode("utf-8", "replace").rstrip()
                if text:
                    self.rec.log(text)
            return await proc.wait()
        except asyncio.CancelledError:
            from .control import request_stop

            request_stop(self.opts.archive)  # 처리 중이던 방까지 마치고 멈추게 한다
            await proc.wait()
            raise

    # ---- 흐름 ----
    async def _heartbeat(self, stage: str) -> None:
        """작업 기록을 주기적으로 갱신하고, 하위 명령의 진행 수치를 단계의 done/total로 옮긴다."""
        from .jsonio import read_json

        while True:
            await asyncio.sleep(HEARTBEAT)
            progress = read_json(self.opts.archive / "progress.json")
            done = total = unit = None
            if progress.get("command") == stage == "download":
                info = (progress.get("download") or {})
                done, total, unit = info.get("checked"), info.get("total"), "방×종류"
            elif progress.get("command") == stage == "run":
                walk = (progress.get("phases") or {}).get("walk") or {}
                done, unit = walk.get("rows"), "방"
            self.rec.update(done=done, total=total, unit=unit)

    async def _stage(self, stage: str, stages: list[str], hold: bool) -> tuple[int, str]:
        """한 단계를 실행한다. (종료 코드, 중단 이유). 멈추게 한 오류는 코드 2로 돌려준다."""
        from .cloud import CloudError

        beat = asyncio.create_task(self._heartbeat(stage))
        try:
            code, why = await getattr(self, f"_{stage}")(), ""
        except (CloudError, OSError) as exc:
            self.rec.log(f"{LABELS[stage]} 단계에서 멈춤: {exc}")
            code, why = EXIT_STOPPED, str(exc)
        finally:
            beat.cancel()
        keep = "download" in stages and ("run" not in stages or hold)  # 사이에 화면을 쓰는 내보내기가 없거나 분리 데스크톱이면 받기까지 로그인을 유지한다
        if stage == "snapshot" and not keep:
            await self.chrome.aclose()  # 직접 방식의 run은 화면을 쓰므로 Chrome을 닫는다. 받기 때 다시 로그인한다
            self.chrome, self.session = AsyncExitStack(), None
        self.rec.stage_done(stage, LABELS)
        return code, why

    async def execute(self) -> int:
        stages = self.plan()
        hold = self.opts.method == "desktop"  # 분리 데스크톱은 따로 도므로 받기까지 Chrome을 열어 두고 로그인을 한 번으로 줄인다
        self.rec.start(mode=self.opts.mode, method=self.opts.method, stages=stages, parallel=self.parallel)
        steps = [["snapshot", "run"] if self.parallel and s == "snapshot" else [s] for s in stages if not (self.parallel and s == "run")]
        try:
            for step in steps:
                self.rec.set_stages([(s, LABELS[s]) for s in step], stages.index(step[0]) + 1, len(stages))
                results = await asyncio.gather(*(self._stage(s, stages, hold) for s in step))
                for stage, (code, why) in zip(step, results):
                    self.codes[stage] = code
                for stage, (code, why) in zip(step, results):
                    if code == EXIT_STOPPED:
                        return self._end(stage, why)
            return self._end("")
        finally:
            await self.chrome.aclose()
            await self._wait_desktop_exit()

    async def _wait_desktop_exit(self) -> None:
        """run이 끝났어도 분리 데스크톱이 로그오프하는 동안은 잠깐 걸린다. 끝나기를 기다린다."""
        proc = self.desktop_proc
        if proc is None or proc.returncode is not None:
            return
        try:
            await asyncio.wait_for(proc.wait(), 120)
        except asyncio.TimeoutError:
            self.rec.log("분리 데스크톱이 아직 끝나지 않았습니다. 검은 창을 확인하세요.")

    def _end(self, failed_stage: str, reason: str = "") -> int:
        code = final_code(self.codes)
        state = "finished" if code in (EXIT_OK, EXIT_PROBLEM) and not failed_stage else "failed"
        if failed_stage:
            cancelled = self._cancelled_by_user(failed_stage)
            state = "stopped" if cancelled else "failed"
            why = "사용자가 취소했습니다" if cancelled else (reason or f"종료 코드 {self.codes.get(failed_stage)}")
            message = f"{LABELS[failed_stage]} 단계에서 멈췄습니다: {why}"
        else:
            message = {EXIT_OK: "끝났습니다.", EXIT_PROBLEM: "끝났지만 일부 항목이 실패했습니다. last_run과 로그를 확인하세요.",
                       EXIT_NOTHING_DONE: "방을 열었지만 거의 내보내지 못했습니다."}.get(code, "끝났습니다.")
        self.rec.finish(state, code, message)
        return code

    def _cancelled_by_user(self, stage: str) -> bool:
        from .jsonio import read_json

        job = read_json(self.opts.archive / "desktop_job.json")
        return stage == "run" and str(job.get("message", "")).startswith("사용자가 취소")


def run_refresh(opts: RefreshOptions, echo=print) -> int:
    rec = JobRecorder(opts.archive, "refresh", echo)
    flow = Refresh(opts, rec)
    try:
        return asyncio.run(flow.execute())
    except KeyboardInterrupt:
        rec.finish("stopped", EXIT_STOPPED, "사용자가 중단했습니다.")
        return EXIT_STOPPED
    except Exception as exc:  # 예기치 못한 오류도 기록을 남기고 중단으로 끝낸다
        rec.finish("failed", EXIT_STOPPED, f"예기치 못한 오류로 멈췄습니다: {type(exc).__name__}: {exc}")
        return EXIT_STOPPED


def refresh_command(args, config: Path) -> int:
    """cli의 refresh 명령."""
    method = choose_method(args.method)
    notes = precautions(method, args.mode, args.read_unread)
    out = sys.stderr if args.json else sys.stdout
    echo = lambda text: print(text, file=out, flush=True)  # noqa: E731
    if not args.yes:
        echo("시작 전 확인")
        for item in notes:
            echo(f"- {item['message']}")
        if input("진행하려면 y를 입력: ").strip().lower() != "y":
            echo("취소했습니다.")
            return EXIT_STOPPED
    code = run_refresh(RefreshOptions(args.archive, config, args.profile, args.mode, method, args.read_unread), echo)
    if args.json:
        from .agent_status import collect_agent_status

        print(json.dumps(collect_agent_status(args.archive, config), ensure_ascii=False))
    return code
