"""웹 대시보드 서버. 이 프로세스(터미널 창)가 켜져 있는 동안만 동작하고, 창을 닫으면 함께 꺼진다.

같은 프로젝트 폴더에서는 하나만 켜진다. 이미 켜져 있으면 새로 띄우지 않고 그 주소를 브라우저에서 연다.
127.0.0.1에서만 받고, 화면이 보내는 요청에는 실행 때마다 새로 만드는 토큰이 있어야 한다(다른 웹페이지가 몰래 작업을 시키지 못하게).
"""
from __future__ import annotations

import io
import json
import math
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .config import TIME, ConfigError, load_policy, save_backup, save_pinned_rows, save_schedule
from .control import STOP_KEY
from .features import (CLEANUP_APPROVE_PATH, CLEANUP_PREVIEW_PATH, SCHEDULE_PATH, SUGGEST_PATH, FeatureError, build_argv,
                       get_feature, public_view, setting_values)
from .jobs import JobBusy, JobRunner
from .jsonio import read_json, write_text
from .location import KEEP, MOVE, Plan, archive_path, configured_path, pick_folder, plan_change, size_text, use_folder
from .naming import is_local_id
from .rooms import Room, catalog, choose, view as rooms_view
from .schedule import IDLE_SECONDS, Scheduler
from .store import ATTACHMENTS_FILE, load_index
from .verify import SUMMARY_FILE
from .walk_policy import pending_notice

WEB = Path(__file__).parent / "web"
ICON = Path(__file__).with_name("icon.ico")
STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
MAX_BODY = 64 * 1024
LOG_DIR = Path(__file__).resolve().parent.parent / "logs"  # 실행 로그 파일(프로젝트 폴더 안, git 제외)
SCHEDULE_TICK = 30  # 예약 실행 시각을 확인하는 간격(초)
STATS_TTL = 60  # 집계는 방 수만큼 파일을 읽어 오래 걸리므로 이 시간(초)마다만 다시 한다
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".wmv", ".3gp", ".webm", ".m4v", ".mpg", ".mpeg", ".flv"}  # 미디어 중 이 확장자는 동영상, 나머지는 사진
LOCK_FILE, URL_FILE = "dashboard.lock", "dashboard.url"  # LOG_DIR에 둔다. 켜져 있는 동안 잠금을 잡고 주소를 적는다
EXIT_ALREADY_RUNNING = 4  # 실행 파일(KakaoTalk-Archive.cmd)이 이 종료 코드를 보고 마지막 안내를 고른다
WINDOW_TITLE = "KakaoTalk Archive — 이 창을 닫으면 꺼집니다"


def _mtime(path: Path) -> str | None:
    return datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds") if path.exists() else None


def _verify_counts(path: Path) -> dict | None:
    """마지막 검증의 방 수·일치·의심·판정 불가. 파일이 없거나 읽을 수 없으면 None."""
    try:
        return read_json(path) or None
    except (OSError, ValueError):
        return None


def _names(value) -> tuple[str, ...]:
    """화면이 보낸 사람 조건의 이름들. 올바르지 않으면 빈 묶음."""
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and 0 < len(v.strip()) <= 50 and v.isprintable() for v in value):
        return ()
    return tuple(sorted({v.strip() for v in value}))


def collect_status(archive: Path) -> dict:
    """작업별 상태(빠르게 읽는 것만). 파일이 없으면 해당 값은 None이다."""
    state = read_json(archive / "walk_state.json")
    inbox, last = archive / "_inbox", state.get("lastRun")
    pending = len(list(inbox.glob("*.txt"))) if inbox.exists() else 0
    return {"pendingNotice": pending_notice(state.get("pending") or {}) if pending else "",
            "archiveExists": archive.exists(), "coveredThrough": state.get("coveredThrough"),
            "lastRun": {"rangeStart": last.get("rangeStart"), "stopped": last.get("stopped", False), "failed": len(last.get("failed", [])) + last.get("unopened", 0)} if last else None,
            "pendingExports": pending,
            "search": read_json(archive / "state.json").get("lastSearch"),
            "snapshotAt": _mtime(archive / "cloud_snapshot.json"), "syncAt": _mtime(archive / "sync_state.json"),
            "verifiedAt": _mtime(archive / "verify.md"), "verify": _verify_counts(archive / SUMMARY_FILE)}


def collect_data_stats(archive: Path) -> dict:
    """백업 폴더에 실제로 저장된 데이터의 양. 방마다 파일을 읽으므로 오래 걸릴 수 있다(읽기만 한다)."""
    rooms = local_rooms = messages = text_bytes = trashed = 0
    first = last = last_backup = ""
    kinds = {"photo": [0, 0], "video": [0, 0], "file": [0, 0]}  # [개수, 바이트]
    room_details = []
    directories = {path.parent for name in ("manifest.json", ATTACHMENTS_FILE) for path in archive.glob(f"*/{name}")}
    for directory in sorted(directories):
        info = read_json(directory / "manifest.json")
        rooms += bool(info)
        local_rooms += is_local_id(info.get("id", ""))
        message_count = info.get("messageCount", 0)
        messages += message_count
        first = min(filter(None, (first, info.get("firstDate") or "")), default="")
        last = max(last, info.get("lastDate") or "")
        last_backup = max(last_backup, info.get("lastBackupAt") or "")
        text_bytes += sum(p.stat().st_size for p in (directory / "messages").glob("*.txt"))
        index = load_index(directory)
        attachments = sum(map(len, index.values()))
        if info or attachments:
            room_id, _, title = directory.name.partition("_")
            room_details.append({"id": room_id, "title": info.get("title") or title or directory.name,
                                 "folder": directory.name, "messages": message_count if info else None,
                                 "lastDate": info.get("lastDate"), "attachments": attachments})
        for kind, records in index.items():
            for rec in records.values():
                trashed += "trashedAt" in rec
                bucket = "file" if kind == "files" else "video" if Path(rec["name"]).suffix.lower() in VIDEO_EXTENSIONS else "photo"
                kinds[bucket][0] += 1
                kinds[bucket][1] += rec.get("size", 0)
    return {"rooms": rooms, "localRooms": local_rooms, "messages": messages, "textBytes": text_bytes, "firstDate": first or None, "lastDate": last or None,
            "lastBackupAt": last_backup or None, "trashed": trashed,
            "roomDetails": sorted(room_details, key=lambda room: room["lastDate"] or "", reverse=True),
            **{k: {"count": c, "bytes": b} for k, (c, b) in kinds.items()}}


class StatsCache:
    """collect_data_stats를 뒤에서 계산해 두고 화면 요청에는 마지막 결과를 바로 돌려준다(오래되었거나 작업이 끝났으면 다시 계산)."""

    def __init__(self, archive: Path, ttl: float = STATS_TTL) -> None:
        self.archive, self.ttl = archive, ttl
        self._lock = threading.Lock()
        self._value: dict | None = None
        self._at = 0.0
        self._busy = False

    def get(self, job_ended_at: float | None = None) -> dict:
        with self._lock:
            stale = self._value is None or time.time() - self._at > self.ttl or (job_ended_at is not None and job_ended_at > self._at)
            if stale and not self._busy:
                self._busy = True
                threading.Thread(target=self._refresh, daemon=True).start()
            return self._value or {"computing": True}

    def _refresh(self) -> None:
        started = time.time()
        try:
            value = collect_data_stats(self.archive)
        except (OSError, ValueError):  # 쓰는 도중인 파일을 읽었으면 이번 집계는 건너뛰고 다음에 다시 한다
            value = None
        with self._lock:
            if value is not None:
                self._value, self._at = value, started
            self._busy = False


def _filters(values: dict) -> tuple[tuple[str, ...], datetime | None, int, list[str]]:
    """정리 조건을 (종류, 기준 날짜, 최소 바이트, cleanup 명령에 붙일 인자)로 바꾼다."""
    from .cleanup import CLEANUP_KINDS

    try:
        kind = values.get("kind", "all")
        kinds = CLEANUP_KINDS[kind]
        raw_date = values.get("older_than", "")
        older_than = datetime.strptime(raw_date, "%Y-%m-%d") if raw_date else None
        min_mb = float(values.get("min_mb", 0))
        if not math.isfinite(min_mb) or min_mb < 0:
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError):
        raise FeatureError("종류, 날짜와 최소 크기를 확인하세요.") from None
    argv = ["--kind", kind, *(["--older-than", raw_date] if older_than else []), *(["--min-mb", str(min_mb)] if min_mb else [])]
    return kinds, older_than, int(min_mb * 1e6), argv


def open_folder(path: Path) -> None:
    """파일 탐색기로 폴더를 연다. 검증 보고서(.md)는 Windows에 연결된 앱이 없을 수 있어 메모장으로 연다."""
    if sys.platform == "win32" and path.suffix == ".md":
        subprocess.Popen(["notepad.exe", str(path)])
    elif sys.platform == "win32":
        os.startfile(path)
    else:
        subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(path)], check=False)


def _plan_view(plan_id: str, plan: Plan) -> dict:
    """폴더를 고른 뒤 화면에 보여 줄 확인 내용과 선택지."""
    amount = f"파일 {plan.files:,}개 · {size_text(plan.size)}"
    lines, actions = [], []
    if plan.subfolder:
        lines.append(f"고른 폴더에 다른 파일이 있어 그 안의 {plan.target.name} 폴더를 씁니다.")
    if plan.existing_backup:
        lines.append("그 폴더에는 이미 백업이 있습니다. 그 백업을 이어서 씁니다. 지금 백업 폴더의 파일은 그대로 남고 합쳐지지 않습니다.")
        actions.append({"id": KEEP, "label": "그 백업 쓰기"})
    elif plan.files:
        lines.append(f"지금 백업: {amount}")
        if plan.can_move:
            lines.append("옮기면 새 폴더에서 이어서 백업하고 원래 폴더는 없어집니다. 다른 드라이브면 복사해 대조한 뒤 지우므로 오래 걸릴 수 있습니다.")
            actions.append({"id": MOVE, "label": "백업 옮기기"})
        else:
            lines.append(plan.move_blocked)
        lines.append("옮기지 않으면 지금 파일은 원래 폴더에 남고, 새 폴더는 처음부터 백업합니다.")
        actions.append({"id": KEEP, "label": "옮기지 않고 위치만 바꾸기"})
    else:
        actions.append({"id": KEEP, "label": "이 폴더 쓰기"})
    return {"planId": plan_id, "path": str(plan.target), "lines": lines, "warning": plan.warning, "actions": actions}


class Dashboard:
    def __init__(self, archive: Path | None, config: Path) -> None:
        """archive가 None이면 설정의 백업 폴더를 따르고, 화면에서 바꿀 수 있다."""
        self.config, self._follow_config, self.folder_error = config, archive is None, ""
        self.archive = archive or Path("archive")
        self.picker = pick_folder
        self._picking = threading.Lock()
        self._plan: tuple[str, Plan] | None = None
        self.token = secrets.token_urlsafe(24)
        self.runner = JobRunner(self.archive, LOG_DIR)
        self.stats = StatsCache(self.archive)
        self.scheduler = Scheduler(LOG_DIR)
        self.opener = open_folder
        self.quit_event = threading.Event()
        self._review_lock = threading.Lock()
        self._rooms_lock = threading.Lock()
        self._cleanup_review: tuple[str, list[str]] | None = None
        self.refresh_folder()

    def refresh_folder(self) -> None:
        """설정의 백업 폴더가 바뀌었으면(화면·명령줄·파일 수정) 따라간다. 작업 중에는 바꾸지 않는다."""
        if not self._follow_config or self.runner.running():
            return
        try:
            path, error = archive_path(self.config), ""
        except ConfigError as exc:
            error = str(exc)
            try:
                path = configured_path(self.config)
            except ConfigError:
                path = self.archive
        self.folder_error = error
        if path != self.archive:
            self.archive = self.runner.archive = path
            self.stats = StatsCache(path)
            with self._review_lock:
                self._cleanup_review = None

    def require_folder(self) -> None:
        self.refresh_folder()
        if self.folder_error:
            raise FeatureError(self.folder_error)

    def choose_folder(self) -> dict:
        """폴더 선택 창을 열고, 고른 폴더로 바꾸면 무엇이 일어나는지 돌려준다(아직 바꾸지 않는다)."""
        if not self._follow_config:
            raise FeatureError("--archive로 켠 대시보드에서는 백업 폴더를 바꿀 수 없습니다.")
        if self.runner.running():
            raise JobBusy("실행 중인 작업이 끝난 뒤 백업 폴더를 바꿀 수 있습니다.")
        if not self._picking.acquire(blocking=False):
            raise JobBusy("폴더 선택 창이 이미 열려 있습니다. 작업 표시줄을 확인하세요.")
        try:
            self._plan = None
            chosen = self.picker(self.archive)
            if chosen is None:
                return {"planId": None}
            plan = plan_change(self.config, chosen)
        except ConfigError as exc:
            raise FeatureError(str(exc)) from exc
        finally:
            self._picking.release()
        self._plan = secrets.token_urlsafe(24), plan
        return _plan_view(*self._plan)

    def change_folder(self, body: dict) -> None:
        """choose_folder가 보여 준 계획대로 바꾼다. 경로는 화면이 아니라 서버가 보관한 계획에서 가져온다."""
        review, action = self._plan, body.get("action")
        if review is None or body.get("planId") != review[0] or action not in (MOVE, KEEP):
            raise FeatureError("폴더를 다시 고르세요.")
        if self.runner.running():
            raise JobBusy("실행 중인 작업이 끝난 뒤 백업 폴더를 바꿀 수 있습니다.")
        plan = review[1]
        if action == MOVE:
            command = [sys.executable, "-m", "kakaotalk_archive", "--config", str(self.config), "folder", str(plan.target), "--move"]
            self.runner.start("folder", "백업 폴더 옮기기", command, False)
        else:
            try:
                use_folder(self.config, plan)
            except ConfigError as exc:
                raise FeatureError(str(exc)) from exc
            self.runner.forget()  # 끝난 작업의 결과는 이전 폴더 것이다
            self.refresh_folder()
        self._plan = None

    def features_view(self) -> dict:
        try:
            policy = load_policy(self.config)
            pinned, cleanup_rooms = policy.pinned_rows, sorted(policy.cleanup_allow)
        except (OSError, ValueError):
            pinned, cleanup_rooms = 0, []  # 설정 오류는 작업을 실행할 때 안내한다
        view = public_view({"pinned_rows": pinned}, offer_desktop=sys.platform == "win32" and not _in_remote_session())  # 분리 데스크톱 안에서는 권할 필요가 없다
        return view | {"stopKey": STOP_KEY, "cleanupRooms": cleanup_rooms}

    def state(self) -> dict:
        self.refresh_folder()
        job = self.runner.snapshot()
        folder = {"path": str(self.archive.resolve()), "error": self.folder_error, "changeable": self._follow_config}
        if job and job["feature"] == "folder" and job["state"] != "done":  # 옮기는 중에 파일을 열면 옮기지 못한다
            return {"status": None, "data": None, "folder": folder, "job": job}
        return {"status": collect_status(self.archive), "data": self.stats.get((job or {}).get("endedAt")), "folder": folder, "job": job,
                "schedule": self.schedule_view()}

    def schedule_view(self) -> dict:
        try:
            policy = load_policy(self.config)
        except (OSError, ValueError) as exc:
            return {"error": str(exc)}
        now, at = datetime.now(), policy.schedule_time
        last = self.scheduler.state()
        return {"time": at, "readUnread": policy.schedule_read_unread, "idleMinutes": IDLE_SECONDS // 60,
                "next": self.scheduler.next_run(at, now).isoformat(timespec="minutes") if at else None,
                "waiting": self.scheduler.waiting if at else "",
                "last": last if last.get("result") else None}

    def change_schedule(self, body: dict) -> None:
        """예약 실행을 저장하거나(time "HH:MM") 끈다(time ""). 켤 때는 화면 조작 안내를 확인해야 한다."""
        at, read_unread = body.get("time"), body.get("readUnread")
        if not isinstance(at, str) or (at and not TIME.fullmatch(at)) or not isinstance(read_unread, bool):
            raise FeatureError("예약 시각을 입력하세요.")
        if at and body.get("confirmed") is not True:
            raise FeatureError("예약 전 안내를 읽고 확인에 체크하세요")
        try:
            save_schedule(self.config, at, read_unread)
        except ConfigError as exc:
            raise FeatureError(str(exc)) from exc
        self.scheduler.skip_past(at, datetime.now())

    def tick_schedule(self, now: datetime | None = None) -> None:
        """예약 시각이 되었으면 내보내기를 시작한다. 설정이나 기록을 읽지 못하면 이번에는 넘어간다."""
        try:
            policy = load_policy(self.config)
            values = {"read_unread": policy.schedule_read_unread}
            self.scheduler.tick(policy.schedule_time, now or datetime.now(), self.runner.running(),
                                lambda: self.start_job({"feature": "backup", "values": values, "confirmed": True}))
        except (OSError, ValueError):
            pass

    def open_archive(self, report: bool = False) -> None:
        self.require_folder()
        if not self.archive.is_dir():
            raise FeatureError("백업 폴더가 아직 없습니다. 먼저 대화를 내보내세요.")
        target = self.archive / "verify.md" if report else self.archive
        if not target.exists():
            raise FeatureError("검증 보고서가 아직 없습니다. 먼저 백업 검증을 실행하세요.")
        self.opener(target)  # 여는 곳은 서버가 정한 백업 폴더와 검증 보고서뿐이다(화면이 경로를 정하지 못한다)

    def _room_selection(self):
        self.require_folder()
        try:
            return load_policy(self.config), catalog(self.archive)
        except ConfigError as exc:
            raise FeatureError(str(exc)) from exc
        except (OSError, ValueError, KeyError):
            raise FeatureError("설정 또는 백업 기록을 읽지 못했습니다. 잠시 뒤 다시 시도하세요.") from None

    def rooms(self) -> dict:
        return rooms_view(*self._room_selection())

    def change_rooms(self, body: dict) -> dict:
        """방 선택을 바꿔 설정 파일에 저장하고 새 목록을 돌려준다. 한 번에 한 가지만 바꾼다."""
        if self.runner.running():
            raise JobBusy("실행 중인 작업이 끝난 뒤 백업 대상을 바꿀 수 있습니다.")
        with self._rooms_lock:
            policy, rooms = self._room_selection()
            mode, ids, rule, removed = (body.get(k) for k in ("mode", "ids", "addRule", "removeRule"))
            if mode in ("all", "allow"):
                policy.mode = mode
            elif isinstance(ids, list) and all(isinstance(i, str) and re.fullmatch(r"[\w+=-]+", i) for i in ids) and isinstance(body.get("include"), bool):
                listed = {r["id"] for r in rooms_view(policy, rooms)["rooms"]}
                if not set(ids) <= listed:
                    raise FeatureError("방 목록이 바뀌었습니다. 새로고침한 뒤 다시 고르세요.")
                choose(policy, [rooms.get(i) or Room(i) for i in ids], body["include"])
            elif names := _names(rule):  # 대화한 적 없는 참여자도 검색으로 찾으므로 아는 이름이 아니어도 받는다
                if len(names) == 1:
                    policy.people.add(names[0])
                else:
                    policy.together.add(names)
            elif names := _names(removed):
                if len(names) == 1:
                    policy.people.discard(names[0])
                policy.together.discard(names)
            else:
                raise FeatureError("목록에 있는 방이나 사람 이름을 고르세요.")
            try:
                save_backup(self.config, policy)
            except ConfigError as exc:
                raise FeatureError(str(exc)) from exc
            return rooms_view(policy, rooms)

    def start_job(self, body: dict) -> None:
        feature = get_feature(str(body.get("feature", "")))
        self.require_folder()
        values = body.get("values", {})
        if not isinstance(values, dict):
            raise FeatureError("설정 형식이 올바르지 않습니다")
        argv = build_argv(feature, values)
        if feature.notice and body.get("confirmed") is not True:
            raise FeatureError("실행 전 안내를 읽고 확인에 체크하세요")
        if self.runner.running():
            raise JobBusy("다른 작업이 실행 중입니다. 끝나거나 멈춘 뒤에 실행하세요.")
        if feature.id in ("backup", "download"):
            try:
                policy = load_policy(self.config)
            except ConfigError as exc:
                raise FeatureError(str(exc)) from exc
            if policy.mode == "allow" and not policy.allow and not policy.rules:
                raise FeatureError("‘조건에 맞는 방만’인데 사람 조건도 직접 넣은 방도 없어 아무것도 저장되지 않습니다. ‘백업 대상’에서 고르세요.")
        try:
            if (pinned := setting_values(feature, values).get("pinned_rows")) is not None:
                save_pinned_rows(self.config, pinned)  # 화면에서 입력한 설정은 설정 파일에 저장해 다음에도 쓴다
        except ConfigError as exc:
            raise FeatureError(str(exc)) from exc
        command = [sys.executable, "-m", "kakaotalk_archive", "--archive", str(self.archive), "--config", str(self.config), *argv]
        followup = [sys.executable, "-m", "kakaotalk_archive", "--archive", str(self.archive), "verify"] if feature.verify_after else None
        self.runner.start(feature.id, feature.title, command, feature.graceful_stop, followup)

    def save_pending(self, body: dict) -> None:
        """중단되어 보관 중인 내보내기를 백업에 저장한다(카카오톡은 조작하지 않는다)."""
        self.require_folder()
        if body.get("confirmed") is not True:
            raise FeatureError("저장하면 비는 구간을 확인하고 저장을 승인하세요.")
        base = [sys.executable, "-m", "kakaotalk_archive", "--archive", str(self.archive)]
        self.runner.start("save_pending", "내보낸 파일 저장", [*base, "--config", str(self.config), "process"], False, [*base, "verify"])

    def suggest_attachments(self, values: dict) -> dict:
        from .cleanup import CleanupError, room_totals, suggest, write_suggestions

        self.require_folder()
        if self.runner.running():
            raise JobBusy("백업이 바뀔 수 있어 실행 중인 작업이 끝난 뒤 후보를 찾을 수 있습니다.")
        room = values.get("room", "")
        if not isinstance(room, str) or (room and not re.fullmatch(r"[\w+=-]+", room)):
            raise FeatureError("방 선택을 확인하세요.")
        kinds, older_than, min_bytes, _ = _filters(values)
        try:
            items = suggest(self.archive, kinds, {room} if room else None, older_than, min_bytes)
        except CleanupError as exc:
            raise FeatureError(str(exc)) from exc
        except (OSError, ValueError):
            raise FeatureError("백업 기록을 읽지 못했습니다. 잠시 뒤 다시 시도하세요.") from None
        output = io.StringIO(newline="")
        write_suggestions(output, items)
        return {"count": len(items), "bytes": sum(item.size for item in items), "csv": output.getvalue(),
                "rooms": [{"id": rid, "title": title, "count": count, "bytes": size} for rid, title, count, size in room_totals(items)]}

    def preview_cleanup(self, values: dict) -> dict:
        from .cleanup import KIND_LABELS, CleanupError, prepare_cleanup

        self.require_folder()
        if self.runner.running():
            raise JobBusy("실행 중인 작업이 끝난 뒤 후보를 확인하세요.")
        with self._review_lock:
            self._cleanup_review = None
        room = values.get("room")
        if not isinstance(room, str) or not re.fullmatch(r"[\w+=-]+", room):
            raise FeatureError("정리할 방을 고르세요.")
        kinds, older_than, min_bytes, filter_argv = _filters(values)
        raw_limit = str(values.get("limit", ""))
        try:
            limit = int(raw_limit) if raw_limit else 0
            if raw_limit and (not raw_limit.isdecimal() or limit < 1):
                raise ValueError
        except (TypeError, ValueError):
            raise FeatureError("옮길 최대 개수를 확인하세요.") from None
        try:
            directory, plan = prepare_cleanup(self.archive, room, load_policy(self.config), kinds, limit, older_than, min_bytes)
        except (CleanupError, ConfigError) as exc:
            raise FeatureError(str(exc)) from exc
        except (OSError, ValueError, KeyError):
            raise FeatureError("설정 또는 백업 기록을 읽지 못했습니다.") from None

        review_id = None
        if plan.candidates:
            review_id = secrets.token_urlsafe(24)
            command = [sys.executable, "-m", "kakaotalk_archive", "--archive", str(self.archive), "--config", str(self.config),
                       "cleanup", "--room", room, *filter_argv, "--limit", str(limit), "--headed", "--approve", plan.token]
            with self._review_lock:
                self._cleanup_review = review_id, command
        return {"reviewId": review_id, "room": directory.name.partition("_")[2], "skipped": plan.skipped,
                "candidates": [{"name": c.name, "kind": KIND_LABELS[c.kind], "bytes": c.size} for c in plan.candidates]}

    def approve_cleanup(self, body: dict) -> None:
        if body.get("confirmed") is not True:
            raise FeatureError("후보 목록을 확인하고 휴지통 이동을 승인하세요.")
        with self._review_lock:
            review = self._cleanup_review
            if review is None or body.get("reviewId") != review[0]:
                raise FeatureError("승인할 후보 목록을 다시 확인하세요.")
            feature = get_feature("cleanup")
            self.runner.start(feature.id, feature.title, review[1], feature.graceful_stop)
            self._cleanup_review = None

    def make_handler(self):
        dash = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:  # 터미널 창을 요청 기록으로 어지럽히지 않는다
                pass

            def _send(self, code: int, payload: bytes, content_type: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", content_type if content_type.startswith("image/") else f"{content_type}; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(payload)

            def _json(self, code: int, data: dict) -> None:
                self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json")

            def _guard(self, api: bool) -> bool:
                port = self.server.server_address[1]
                if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):  # 다른 이름으로 접근(DNS 리바인딩)을 막는다
                    self._json(403, {"error": "허용되지 않은 접근입니다"})
                    return False
                if api and not secrets.compare_digest(self.headers.get("X-Token", ""), dash.token):
                    self._json(403, {"error": "화면이 낡았습니다. 브라우저에서 새로고침하세요"})
                    return False
                return True

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                if path == "/icon.ico":
                    if self._guard(False):
                        self._send(200, ICON.read_bytes(), "image/x-icon")
                elif path in STATIC:
                    if self._guard(False):
                        name, ctype = STATIC[path]
                        text = (WEB / name).read_text(encoding="utf-8")
                        if name == "index.html":  # 토큰은 첫 화면에만 넣는다(다른 사이트가 스크립트로 가져가도 보이지 않게)
                            text = text.replace("{{TOKEN}}", dash.token)
                        self._send(200, text.encode("utf-8"), ctype)
                elif path == "/api/ping":  # 켜져 있는 대시보드를 알아보는 용도. 토큰 없이 Host만 확인하고 상태는 담지 않는다
                    if self._guard(False):
                        self._json(200, {"ok": True, "tool": "kakaotalk-archive", "session": _windows_session()})
                elif path in ("/api/features", "/api/state", "/api/rooms"):
                    if self._guard(True):
                        read = {"/api/features": dash.features_view, "/api/state": dash.state, "/api/rooms": dash.rooms}[path]
                        try:
                            self._json(200, read())
                        except FeatureError as exc:
                            self._json(400, {"error": str(exc)})
                else:
                    self._json(404, {"error": "없는 주소입니다"})

            def do_POST(self) -> None:
                path = self.path.split("?", 1)[0]
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    return self._json(413, {"error": "요청이 너무 큽니다"})
                # 거절할 요청도 본문을 먼저 다 읽는다. 읽지 않은 본문을 남긴 채 연결을 닫으면 Windows가 연결을 강제로 끊어(RST) 상대가 응답을 받지 못할 수 있다
                raw = self.rfile.read(max(length, 0))
                if not self._guard(True):
                    return
                try:
                    body = json.loads(raw or b"{}")
                    if not isinstance(body, dict):
                        raise ValueError
                except ValueError:
                    return self._json(400, {"error": "요청 형식이 올바르지 않습니다"})
                try:
                    if path == "/api/run":
                        dash.start_job(body)
                    elif path == "/api/save-pending":
                        dash.save_pending(body)
                    elif path == SUGGEST_PATH:
                        return self._json(200, dash.suggest_attachments(body))
                    elif path == CLEANUP_PREVIEW_PATH:
                        return self._json(200, dash.preview_cleanup(body))
                    elif path == CLEANUP_APPROVE_PATH:
                        dash.approve_cleanup(body)
                    elif path == "/api/folder/pick":
                        return self._json(200, dash.choose_folder())
                    elif path == "/api/folder/apply":
                        dash.change_folder(body)
                    elif path == "/api/rooms":
                        return self._json(200, dash.change_rooms(body))
                    elif path == SCHEDULE_PATH:
                        dash.change_schedule(body)
                    elif path == "/api/stop":
                        dash.runner.stop(force=body.get("force") is True)
                    elif path == "/api/open":
                        dash.open_archive(report=body.get("target") == "report")
                    elif path == "/api/quit":
                        if dash.runner.running():
                            raise JobBusy("작업이 실행 중입니다. 먼저 멈춘 뒤 종료하세요.")
                        dash.quit_event.set()
                    else:
                        return self._json(404, {"error": "없는 주소입니다"})
                except (FeatureError, JobBusy) as exc:
                    return self._json(409 if isinstance(exc, JobBusy) else 400, {"error": str(exc)})
                self._json(200, dash.state())

        return Handler


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False  # Windows에서는 켜 두면 이미 쓰는 포트에도 겹쳐 열리므로 끈다


def _bind(dash: Dashboard, port: int) -> ThreadingHTTPServer:
    for candidate in range(port, port + 20):
        try:
            return _Server(("127.0.0.1", candidate), dash.make_handler())
        except OSError:
            continue
    raise SystemExit(f"사용할 수 있는 포트를 찾지 못했습니다({port}~{port + 19}). 다른 대시보드가 켜져 있는지 확인하세요.")


def _try_lock(path: Path):
    """잠금 파일을 잡아 연 파일을 돌려준다. 다른 프로세스가 잡고 있으면 None. 프로세스가 끝나면(창을 닫아도) 운영체제가 푼다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _on_console_close(dash: "Dashboard"):
    """검은 창을 닫거나 로그오프·시스템 종료를 하면 돌고 있는 작업과 그 아래 프로세스(Chrome 등)를 함께 끝낸다. 돌려준 콜백은 붙들고 있어야 한다."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

    def handle(event):
        if event in (2, 5, 6):  # 창 닫기, 로그오프, 종료
            dash.runner.shutdown()
        return False

    callback = handler_type(handle)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(callback, True)
    return callback


def _windows_session() -> int:
    """이 프로세스가 도는 Windows 세션 번호. 분리 데스크톱은 기존 화면과 번호가 다르다."""
    if sys.platform != "win32":
        return 0
    import ctypes

    session = ctypes.c_ulong()
    ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
    return session.value


def _in_remote_session() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    return bool(ctypes.windll.user32.GetSystemMetrics(0x1000))  # SM_REMOTESESSION


def _show_running(url_file: Path, open_browser: bool, browse=None, wait: float = 5) -> int:
    """이미 켜진 대시보드를 알리고 브라우저로 연다. 막 켜지는 중이면 주소가 적힐 때까지 잠깐 기다린다."""
    deadline = time.time() + wait
    while True:
        try:
            url, _, session = url_file.read_text(encoding="utf-8").strip().partition("\n")
        except OSError:
            url = session = ""
        if url or time.time() >= deadline:
            break
        time.sleep(0.2)
    elsewhere = session not in ("", str(_windows_session()))
    if url and elsewhere and _in_remote_session():
        # 그 대시보드를 열면 작업이 이 화면이 아니라 기존 화면의 카카오톡을 조작한다
        print("기존 화면에서 켠 대시보드가 있습니다. 기존 화면의 대시보드에서 [종료]를 누른 뒤 여기서 다시 실행하세요.", flush=True)
    elif url:
        if elsewhere:
            print("분리 데스크톱에서 켠 대시보드입니다. 작업은 분리 데스크톱에서 실행됩니다.", flush=True)
        print(f"대시보드가 이미 켜져 있습니다. 새로 켜지 않고 브라우저에서 엽니다.\n 주소: {url}", flush=True)
        if open_browser:
            (browse or webbrowser.open)(url)
    else:
        print("대시보드가 이미 켜져 있지만 주소를 확인하지 못했습니다. 먼저 연 창을 확인하세요.", flush=True)
    return EXIT_ALREADY_RUNNING


def _set_window_title(title: str) -> None:
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.kernel32.SetConsoleTitleW(title)


def serve(archive: Path, config: Path, port: int = 8765, open_browser: bool = True, state_dir: Path = LOG_DIR, browse=None) -> int:
    url_file = state_dir / URL_FILE
    lock = _try_lock(state_dir / LOCK_FILE)
    if lock is None:
        return _show_running(url_file, open_browser, browse)
    with lock:
        url_file.unlink(missing_ok=True)  # 지난번에 창을 닫아 남은 주소
        try:
            return _serve(archive, config, port, open_browser, url_file, browse)
        finally:
            url_file.unlink(missing_ok=True)


def _serve(archive: Path, config: Path, port: int, open_browser: bool, url_file: Path, browse=None) -> int:
    dash = Dashboard(archive, config)
    dash.scheduler = Scheduler(url_file.parent)
    server = _bind(dash, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    close_handler = _on_console_close(dash)  # noqa: F841  창이 닫혀도 작업을 남기지 않기 위한 콜백(변수로 붙들어 둔다)
    write_text(url_file, f"{url}\n{_windows_session()}")
    _set_window_title(WINDOW_TITLE)
    bar = "=" * 60
    print(f"{bar}\n KakaoTalk Archive가 켜졌습니다.\n 주소: {url}\n"
          f" 이 창이 켜져 있는 동안만 대시보드가 동작합니다.\n 끝내려면 이 창을 닫으세요. (또는 Ctrl+C)\n{bar}", flush=True)
    if open_browser:
        (browse or webbrowser.open)(url)
    try:
        ticked = 0.0
        while not dash.quit_event.wait(0.5):  # 시간 제한을 두어야 Windows에서 Ctrl+C가 먹는다
            if time.monotonic() - ticked >= SCHEDULE_TICK:
                ticked = time.monotonic()
                dash.tick_schedule()
        time.sleep(0.5)  # 종료 요청에 대한 응답이 화면에 도착한 뒤 끈다
        print("대시보드를 종료합니다.")
    except KeyboardInterrupt:
        print("\n대시보드를 종료합니다.")
    finally:
        dash.runner.shutdown()
        server.shutdown()
    return 0
