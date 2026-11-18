import http.client
import json
import sys
import threading
import time

import pytest

from kakaotalk_archive import features
from kakaotalk_archive.control import PROGRESS_FILE, STOP_FILE, RunControl, request_stop
from kakaotalk_archive.dashboard import Dashboard, _bind, collect_status
from kakaotalk_archive.features import FeatureError, build_argv, get_feature
from kakaotalk_archive.jobs import JobBusy, JobRunner


def argv(feature_id, **values):
    return build_argv(get_feature(feature_id), values)


def test_argv_comes_only_from_the_catalog():
    assert argv("backup") == ["run", "--yes"]
    assert argv("backup", scope="full", limit="3", max_minutes="30") == ["run", "--yes", "--full", "--limit", "3", "--max-minutes", "30.0"]
    assert argv("backup", since="2026-01-01") == ["run", "--yes", "--since", "2026-01-01"]
    assert argv("backup", scope="retry", read_unread=True) == ["run", "--yes", "--retry-failed", "--read-unread"]  # 안읽음·실패 재시도는 내보내기의 옵션이다
    assert argv("backup", scope="latest", pinned_rows="2") == ["run", "--yes"]  # 고정한 방 수는 설정 파일 값이라 명령 인자에 넣지 않는다
    assert argv("download", dry_run=True, max_gb="2") == ["download", "--headed", "--dry-run", "--max-gb", "2.0"]
    assert argv("verify", hash=True) == ["verify", "--hash"]


@pytest.mark.parametrize("feature_id, values", [
    ("backup", {"scope": "full", "since": "2026-01-01"}),  # 함께 쓸 수 없음
    ("backup", {"scope": "retry", "since": "2026-01-01"}),
    ("backup", {"pinned_rows": "-1"}),
    ("backup", {"since": "어제"}),
    ("backup", {"limit": "0"}),
    ("backup", {"limit": "abc"}),
    ("backup", {"scope": "x"}),
    ("backup", {"unknown": "1"}),  # 목록에 없는 설정
    ("verify", {"hash": "yes"}),
    ("cleanup", {}),  # 준비 중인 기능
])
def test_bad_requests_are_rejected(feature_id, values):
    with pytest.raises(FeatureError):
        argv(feature_id, **values)


def test_planned_features_exist_and_only_ready_ones_have_a_command():
    for f in features.FEATURES:
        assert bool(f.command) == (f.status == features.READY)
        assert f.group in {g[0] for g in features.GROUPS}
    assert any(f.status == features.PLANNED for f in features.FEATURES)


def test_control_stop_file_signal_progress_and_stale_signal(tmp_path):
    request_stop(tmp_path)  # 지난 실행이 남긴 신호
    control = RunControl(tmp_path, "run", poll_key=False)
    assert not control.should_stop()  # 시작할 때 지운다
    control.update("순회", rows=3)
    assert json.loads((tmp_path / PROGRESS_FILE).read_text(encoding="utf-8"))["rows"] == 3
    request_stop(tmp_path)
    assert control.should_stop() and control.stopped
    control.finish(2)
    data = json.loads((tmp_path / PROGRESS_FILE).read_text(encoding="utf-8"))
    assert data["state"] == "finished" and data["stopped"] and data["exitCode"] == 2
    assert not (tmp_path / STOP_FILE).exists()
    assert not RunControl().should_stop()  # archive가 없으면 아무것도 하지 않는다


def wait_for(cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_runner_streams_output_refuses_a_second_job_and_stops_a_plain_job(tmp_path):
    runner = JobRunner(tmp_path)
    runner.start("x", "출력", [sys.executable, "-c", "print('안녕 대시보드')"], graceful=False)
    assert wait_for(lambda: runner.snapshot()["state"] == "done")
    job = runner.snapshot()
    assert job["exitCode"] == 0 and "안녕 대시보드" in job["log"]

    runner.start("x", "오래 걸리는 일", [sys.executable, "-c", "import time; time.sleep(60)"], graceful=False)
    with pytest.raises(JobBusy):
        runner.start("y", "또", [sys.executable, "-c", "pass"], graceful=False)
    runner.stop()
    assert wait_for(lambda: runner.snapshot()["state"] == "done")
    assert runner.snapshot()["forced"]


def test_runner_graceful_stop_only_signals(tmp_path):
    code = ("import sys,time,pathlib\np=pathlib.Path(sys.argv[1])\n"
            "while not p.exists(): time.sleep(0.05)\nprint('정리하고 끝')")
    runner = JobRunner(tmp_path)
    runner.start("x", "순회", [sys.executable, "-c", code, str(tmp_path / STOP_FILE)], graceful=True)
    runner.stop()
    assert wait_for(lambda: runner.snapshot()["state"] == "done")
    job = runner.snapshot()
    assert job["exitCode"] == 0 and not job["forced"] and "정리하고 끝" in job["log"]


def test_status_reads_the_archive(tmp_path):
    assert collect_status(tmp_path / "none")["archiveExists"] is False
    (tmp_path / "abc_방").mkdir()
    (tmp_path / "abc_방" / "manifest.json").write_text("{}", encoding="utf-8")
    (tmp_path / "walk_state.json").write_text(json.dumps({"coveredThrough": "2026-11-15T14:46:59", "failed": ["A", "B"]}), encoding="utf-8")
    (tmp_path / "_inbox").mkdir()
    (tmp_path / "_inbox" / "00001.txt").write_text("x", encoding="utf-8")
    status = collect_status(tmp_path)
    assert (status["rooms"], status["failed"], status["pendingExports"], status["coveredThrough"]) == (1, 2, 1, "2026-11-15T14:46:59")


@pytest.fixture
def server(tmp_path):
    dash = Dashboard(tmp_path, tmp_path / "config.toml")
    srv = _bind(dash, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield dash, srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def call(port, method, path, body=None, token=None, host=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Host": host or f"127.0.0.1:{port}"}
    if token:
        headers["X-Token"] = token
    conn.request(method, path, json.dumps(body) if body is not None else None, headers)
    resp = conn.getresponse()
    data = resp.read().decode("utf-8")
    conn.close()
    return resp.status, data


def test_api_requires_the_token_and_a_local_host_name(server):
    dash, port = server
    assert call(port, "GET", "/api/state")[0] == 403  # 토큰 없음
    assert call(port, "POST", "/api/run", {"feature": "verify"})[0] == 403
    assert call(port, "GET", "/api/state", token="wrong")[0] == 403
    assert call(port, "GET", "/api/state", token=dash.token, host="evil.example")[0] == 403  # DNS 리바인딩
    assert call(port, "GET", "/", host="evil.example")[0] == 403
    assert call(port, "GET", "/api/state", token=dash.token)[0] == 200
    assert call(port, "GET", "/api/nothing", token=dash.token)[0] == 404


def test_page_carries_the_token_but_scripts_do_not(server):
    dash, port = server
    assert dash.token in call(port, "GET", "/")[1]
    assert dash.token not in call(port, "GET", "/app.js")[1]


def test_run_endpoint_enforces_confirmation_and_the_catalog(server):
    dash, port = server
    run = lambda body: call(port, "POST", "/api/run", body, token=dash.token)
    assert run({"feature": "backup", "values": {}})[0] == 400  # 안내 확인 없이는 순회하지 않는다
    assert run({"feature": "rm -rf", "values": {}})[0] == 400
    assert run({"feature": "cleanup", "values": {}, "confirmed": True})[0] == 400  # 준비 중
    assert run({"feature": "backup", "values": {"x": 1}, "confirmed": True})[0] == 400
    assert not dash.runner.running()
    status, data = call(port, "GET", "/api/features", token=dash.token)
    assert status == 200 and json.loads(data)["stopKey"] == "F9"


def test_pinned_rows_is_shown_from_the_config_and_saved_when_a_job_starts(server):
    dash, port = server
    dash.config.write_text("[walk]\npinned_rows = 4  # 고정\n", encoding="utf-8")
    view = json.loads(call(port, "GET", "/api/features", token=dash.token)[1])
    backup = next(f for f in view["features"] if f["id"] == "backup")
    assert next(o for o in backup["options"] if o["key"] == "pinned_rows")["default"] == 4
    assert [f["id"] for f in view["features"] if f["group"] == "check"] == ["verify"]  # 탭 구성

    run = lambda body: call(port, "POST", "/api/run", body, token=dash.token)
    assert run({"feature": "backup", "values": {"pinned_rows": "-1"}, "confirmed": True})[0] == 400  # 잘못된 값은 저장하지 않는다
    assert "pinned_rows = 4" in dash.config.read_text(encoding="utf-8")
    assert run({"feature": "backup", "values": {"pinned_rows": "2", "limit": "1"}, "confirmed": False})[0] == 400  # 확인 전에는 저장하지 않는다
    assert "pinned_rows = 4" in dash.config.read_text(encoding="utf-8")

    started = []  # 카카오톡을 건드리지 않도록 실제 실행은 가로챈다
    dash.runner.start = lambda feature_id, title, command, graceful: started.append((feature_id, command, graceful))
    assert run({"feature": "backup", "values": {"pinned_rows": "2", "scope": "retry", "read_unread": True}, "confirmed": True})[0] == 200
    assert "pinned_rows = 2  # 고정" in dash.config.read_text(encoding="utf-8")  # 설정 파일에 저장되고 주석은 남는다
    (feature_id, command, graceful), = started
    assert feature_id == "backup" and graceful and command[command.index("run"):] == ["run", "--yes", "--retry-failed", "--read-unread"]
