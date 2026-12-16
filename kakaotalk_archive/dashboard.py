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

from .config import ConfigError, load_policy, save_pinned_rows
from .control import STOP_KEY
from .features import (CLEANUP_APPROVE_PATH, CLEANUP_PREVIEW_PATH, SUGGEST_PATH, FeatureError, build_argv, get_feature,
                       public_view, setting_values)
from .jobs import JobBusy, JobRunner
from .jsonio import read_json, write_text
from .naming import is_local_id
from .store import ATTACHMENTS_FILE, load_index
from .verify import SUMMARY_FILE
from .walk_policy import pending_notice

WEB = Path(__file__).parent / "web"
STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
MAX_BODY = 64 * 1024
LOG_DIR = Path(__file__).resolve().parent.parent / "logs"  # 실행 로그 파일(프로젝트 폴더 안, git 제외)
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


def collect_status(archive: Path) -> dict:
    """작업별 상태(빠르게 읽는 것만). 파일이 없으면 해당 값은 None이다."""
    state = read_json(archive / "walk_state.json")
    inbox, last = archive / "_inbox", state.get("lastRun")
    pending = len(list(inbox.glob("*.txt"))) if inbox.exists() else 0
    return {"pendingNotice": pending_notice(state.get("pending") or {}) if pending else "",
            "archiveExists": archive.exists(), "coveredThrough": state.get("coveredThrough"),
            "lastRun": {"rangeStart": last.get("rangeStart"), "stopped": last.get("stopped", False), "failed": len(last.get("failed", [])) + last.get("unopened", 0)} if last else None,
            "pendingExports": pending,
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


class Dashboard:
    def __init__(self, archive: Path, config: Path) -> None:
        self.archive, self.config = archive, config
        self.token = secrets.token_urlsafe(24)
        self.runner = JobRunner(archive, LOG_DIR)
        self.stats = StatsCache(archive)
        self.opener = open_folder
        self.quit_event = threading.Event()
        self._review_lock = threading.Lock()
        self._cleanup_review: tuple[str, list[str]] | None = None

    def features_view(self) -> dict:
        try:
            policy = load_policy(self.config)
            pinned, cleanup_rooms = policy.pinned_rows, sorted(policy.cleanup_allow)
        except (OSError, ValueError):
            pinned, cleanup_rooms = 0, []  # 설정 오류는 작업을 실행할 때 안내한다
        view = public_view({"pinned_rows": pinned}, offer_desktop=sys.platform == "win32" and not _in_remote_session())  # 분리 데스크톱 안에서는 권할 필요가 없다
        return view | {"stopKey": STOP_KEY, "cleanupRooms": cleanup_rooms}

    def state(self) -> dict:
        job = self.runner.snapshot()
        return {"status": collect_status(self.archive), "data": self.stats.get((job or {}).get("endedAt")), "job": job}

    def open_archive(self, report: bool = False) -> None:
        if not self.archive.is_dir():
            raise FeatureError("백업 폴더가 아직 없습니다. 먼저 대화를 내보내세요.")
        target = self.archive / "verify.md" if report else self.archive
        if not target.exists():
            raise FeatureError("검증 보고서가 아직 없습니다. 먼저 백업 검증을 실행하세요.")
        self.opener(target)  # 여는 곳은 서버가 정한 백업 폴더와 검증 보고서뿐이다(화면이 경로를 정하지 못한다)

    def start_job(self, body: dict) -> None:
        feature = get_feature(str(body.get("feature", "")))
        values = body.get("values", {})
        if not isinstance(values, dict):
            raise FeatureError("설정 형식이 올바르지 않습니다")
        argv = build_argv(feature, values)
        if feature.notice and body.get("confirmed") is not True:
            raise FeatureError("실행 전 안내를 읽고 확인에 체크하세요")
        if self.runner.running():
            raise JobBusy("다른 작업이 실행 중입니다. 끝나거나 멈춘 뒤에 실행하세요.")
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
        if body.get("confirmed") is not True:
            raise FeatureError("저장하면 비는 구간을 확인하고 저장을 승인하세요.")
        base = [sys.executable, "-m", "kakaotalk_archive", "--archive", str(self.archive)]
        self.runner.start("save_pending", "내보낸 파일 저장", [*base, "--config", str(self.config), "process"], False, [*base, "verify"])

    def suggest_attachments(self, values: dict) -> dict:
        from .cleanup import CleanupError, room_totals, suggest, write_suggestions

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
                self.send_header("Content-Type", f"{content_type}; charset=utf-8")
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
                if path in STATIC:
                    if self._guard(False):
                        name, ctype = STATIC[path]
                        text = (WEB / name).read_text(encoding="utf-8")
                        if name == "index.html":  # 토큰은 첫 화면에만 넣는다(다른 사이트가 스크립트로 가져가도 보이지 않게)
                            text = text.replace("{{TOKEN}}", dash.token)
                        self._send(200, text.encode("utf-8"), ctype)
                elif path in ("/api/features", "/api/state"):
                    if self._guard(True):
                        self._json(200, dash.features_view() if path == "/api/features" else dash.state())
                else:
                    self._json(404, {"error": "없는 주소입니다"})

            def do_POST(self) -> None:
                path = self.path.split("?", 1)[0]
                if not self._guard(True):
                    return
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    return self._json(413, {"error": "요청이 너무 큽니다"})
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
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
    server = _bind(dash, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    write_text(url_file, f"{url}\n{_windows_session()}")
    _set_window_title(WINDOW_TITLE)
    bar = "=" * 60
    print(f"{bar}\n KakaoTalk Archive가 켜졌습니다.\n 주소: {url}\n"
          f" 이 창이 켜져 있는 동안만 대시보드가 동작합니다.\n 끝내려면 이 창을 닫으세요. (또는 Ctrl+C)\n{bar}", flush=True)
    if open_browser:
        (browse or webbrowser.open)(url)
    try:
        while not dash.quit_event.wait(0.5):  # 시간 제한을 두어야 Windows에서 Ctrl+C가 먹는다
            pass
        time.sleep(0.5)  # 종료 요청에 대한 응답이 화면에 도착한 뒤 끈다
        print("대시보드를 종료합니다.")
    except KeyboardInterrupt:
        print("\n대시보드를 종료합니다.")
    finally:
        dash.runner.shutdown()
        server.shutdown()
    return 0
