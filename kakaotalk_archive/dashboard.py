"""웹 대시보드 서버. 이 프로세스(터미널 창)가 켜져 있는 동안만 동작하고, 창을 닫으면 함께 꺼진다.

127.0.0.1에서만 받고, 화면이 보내는 요청에는 실행 때마다 새로 만드는 토큰이 있어야 한다(다른 웹페이지가 몰래 작업을 시키지 못하게).
"""
from __future__ import annotations

import json
import secrets
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .config import ConfigError, load_policy, save_pinned_rows
from .control import STOP_KEY
from .features import FeatureError, build_argv, get_feature, public_view, setting_values
from .jobs import JobBusy, JobRunner
from .jsonio import read_json

WEB = Path(__file__).parent / "web"
STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
MAX_BODY = 64 * 1024


def collect_status(archive: Path) -> dict:
    """백업 폴더의 현황. 읽기만 하며, 파일이 없으면 해당 값은 None이다."""
    def mtime(name: str) -> str | None:
        path = archive / name
        return datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds") if path.exists() else None

    state = read_json(archive / "walk_state.json")
    inbox = archive / "_inbox"
    return {"archiveExists": archive.exists(), "rooms": sum(1 for _ in archive.glob("*/manifest.json")),
            "coveredThrough": state.get("coveredThrough"), "failed": len(state.get("failed", [])),
            "snapshotAt": mtime("cloud_snapshot.json"), "verifiedAt": mtime("verify.md"), "pendingExports": len(list(inbox.glob("*.txt"))) if inbox.exists() else 0}


class Dashboard:
    def __init__(self, archive: Path, config: Path) -> None:
        self.archive, self.config = archive, config
        self.token = secrets.token_urlsafe(24)
        self.runner = JobRunner(archive)
        self.quit_event = threading.Event()

    def features_view(self) -> dict:
        try:
            pinned = load_policy(self.config).pinned_rows
        except ConfigError:
            pinned = 0  # 설정 파일이 잘못되어 있으면 작업을 실행할 때 안내가 나온다
        return public_view({"pinned_rows": pinned}) | {"stopKey": STOP_KEY}

    def state(self) -> dict:
        return {"status": collect_status(self.archive), "job": self.runner.snapshot()}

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
        self.runner.start(feature.id, feature.title, command, feature.graceful_stop)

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
                    elif path == "/api/stop":
                        dash.runner.stop(force=body.get("force") is True)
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


def serve(archive: Path, config: Path, port: int = 8765, open_browser: bool = True) -> int:
    dash = Dashboard(archive, config)
    server = _bind(dash, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    bar = "=" * 60
    print(f"{bar}\n KakaoTalk Archive가 켜졌습니다.\n 주소: {url}\n"
          f" 이 창이 켜져 있는 동안만 대시보드가 동작합니다.\n 끝내려면 이 창을 닫으세요. (또는 Ctrl+C)\n{bar}", flush=True)
    if open_browser:
        webbrowser.open(url)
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
