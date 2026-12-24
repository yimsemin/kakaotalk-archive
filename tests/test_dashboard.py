import http.client
import json
import sys
import threading
import time

import pytest

from kakaotalk_archive import dashboard, features
from kakaotalk_archive.cli import main
from kakaotalk_archive.control import PROGRESS_FILE, STOP_FILE, RunControl, request_stop
from kakaotalk_archive.dashboard import Dashboard, _bind, collect_data_stats, collect_status
from kakaotalk_archive.features import FeatureError, build_argv, get_feature
from kakaotalk_archive.jobs import JobBusy, JobRunner


def argv(feature_id, **values):
    return build_argv(get_feature(feature_id), values)


def test_argv_comes_only_from_the_catalog():
    assert argv("backup") == ["run", "--yes", "--read-unread"]  # 안읽은 방 읽기는 기본으로 선택되어 있다
    assert argv("backup", read_unread=False) == ["run", "--yes"]
    assert argv("backup", read_unread=False, scope="full", limit="3", max_minutes="30") == ["run", "--yes", "--full", "--limit", "3", "--max-minutes", "30.0"]
    assert argv("backup", read_unread=False, scope="since", since="2026-01-01") == ["run", "--yes", "--since", "2026-01-01"]  # 날짜는 '기간 지정'을 골랐을 때만
    assert argv("backup", read_unread=False, save_mode="inbox") == ["run", "--yes", "--inbox-only"]
    assert argv("backup", read_unread=False, scope="latest", pinned_rows="2") == ["run", "--yes"]  # 고정한 방 수는 설정 파일 값이라 명령 인자에 넣지 않는다
    assert argv("download", dry_run=True, max_gb="2") == ["download", "--progress", "--headed", "--dry-run", "--max-gb", "2.0"]
    assert argv("verify", hash=True) == ["verify", "--hash"]


@pytest.mark.parametrize("feature_id, values", [
    ("backup", {"scope": "full", "since": "2026-01-01"}),  # 날짜는 '기간 지정'에서만 쓸 수 있음
    ("backup", {"since": "2026-01-01"}),
    ("backup", {"scope": "since"}),  # 기간 지정인데 날짜가 없음
    ("process", {}),  # 따로 실행하지 않는다(내보내기의 저장 방식으로 고른다)
    ("backup", {"scope": "since", "since": "어제"}),
    ("backup", {"limit": "0"}),
    ("backup", {"limit": "abc"}),
    ("backup", {"scope": "x"}),
    ("backup", {"unknown": "1"}),  # 목록에 없는 설정
    ("verify", {"hash": "yes"}),
    ("cleanup", {}),  # 명령으로 바로 실행하지 않는 기능
])
def test_bad_requests_are_rejected(feature_id, values):
    with pytest.raises(FeatureError):
        argv(feature_id, **values)


def test_every_feature_has_one_execution_path_and_a_tab():
    for f in features.FEATURES:
        assert bool(f.command) + bool(f.preview) + bool(f.schedule) == 1
        assert f.group in {g[0] for g in features.GROUPS}


def test_control_stop_file_signal_progress_and_stale_signal(tmp_path):
    request_stop(tmp_path)  # 지난 실행이 남긴 신호
    control = RunControl(tmp_path, "run", poll_key=False)
    assert not control.should_stop()  # 시작할 때 지운다
    control.stage("walk", rows=3)
    control.stage("unread", attempts=1, exported=1)  # 단계마다 칸이 따로라 서로 덮어쓰지 않는다
    control.stage("walk", exported=2)
    phases = json.loads((tmp_path / PROGRESS_FILE).read_text(encoding="utf-8"))["phases"]
    assert phases == {"walk": {"rows": 3, "exported": 2}, "unread": {"attempts": 1, "exported": 1}}
    request_stop(tmp_path)
    assert control.should_stop() and control.stopped
    control.finish(2, ("aborted", "중단: 이유"))
    data = json.loads((tmp_path / PROGRESS_FILE).read_text(encoding="utf-8"))
    assert data["state"] == "finished" and data["stopped"] and data["exitCode"] == 2 and data["outcome"] == {"kind": "aborted", "text": "중단: 이유"}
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
    assert job["exitCode"] == 0 and any(line.endswith(" 안녕 대시보드") and line[2] == ":" for line in job["log"])  # 줄마다 시각이 붙는다

    runner.start("x", "오래 걸리는 일", [sys.executable, "-c", "import time; time.sleep(60)"], graceful=False)
    with pytest.raises(JobBusy):
        runner.start("y", "또", [sys.executable, "-c", "pass"], graceful=False)
    runner.stop()
    assert wait_for(lambda: runner.snapshot()["state"] == "done")
    assert runner.snapshot()["forced"]


def test_status_reads_the_archive(tmp_path):
    assert collect_status(tmp_path / "none")["archiveExists"] is False
    (tmp_path / "walk_state.json").write_text(json.dumps({"coveredThrough": "2026-11-15T14:46:59", "lastRun": {"rangeStart": "2026-11-01", "stopped": True, "failed": ["A"], "unopened": 1}}), encoding="utf-8")
    (tmp_path / "_inbox").mkdir()
    (tmp_path / "_inbox" / "00001.txt").write_text("x", encoding="utf-8")
    (tmp_path / "verify.json").write_text(json.dumps({"rooms": 10, "ok": 6, "suspect": 3, "undecidable": 1}), encoding="utf-8")
    status = collect_status(tmp_path)
    assert (status["pendingExports"], status["coveredThrough"]) == (1, "2026-11-15T14:46:59")
    assert status["lastRun"] == {"rangeStart": "2026-11-01", "stopped": True, "failed": 2}  # 이름을 아는 실패와 열지 못한 행을 합쳐 센다
    assert collect_status(tmp_path / "none")["lastRun"] is None
    assert status["verify"] == {"rooms": 10, "ok": 6, "suspect": 3, "undecidable": 1}
    assert status["snapshotAt"] is None and status["syncAt"] is None


def test_status_shows_the_counts_written_by_the_verify_command(tmp_path):
    write_room(tmp_path, "pc-1_나", {"id": "pc-1", "title": "나", "messageCount": 0})
    main(["--archive", str(tmp_path), "verify"])
    assert collect_status(tmp_path)["verify"] == {"rooms": 1, "ok": 0, "suspect": 0, "undecidable": 1}


def test_a_second_dashboard_opens_the_running_one_instead_of_starting(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(dashboard.webbrowser, "open", opened.append)
    monkeypatch.setattr(dashboard, "_bind", lambda *args: pytest.fail("두 번째 서버를 띄우면 안 된다"))
    with dashboard._try_lock(tmp_path / dashboard.LOCK_FILE):  # 먼저 켜진 대시보드
        (tmp_path / dashboard.URL_FILE).write_text("http://127.0.0.1:1234/\n", encoding="utf-8")
        code = dashboard.serve(tmp_path / "archive", tmp_path / "config.toml", state_dir=tmp_path)
    assert code == dashboard.EXIT_ALREADY_RUNNING and opened == ["http://127.0.0.1:1234/"]


def test_the_separate_desktop_does_not_open_the_dashboard_of_the_original_screen(tmp_path, monkeypatch):
    # 열면 작업이 분리 데스크톱이 아니라 기존 화면의 카카오톡을 조작한다
    opened = []
    monkeypatch.setattr(dashboard.webbrowser, "open", opened.append)
    monkeypatch.setattr(dashboard, "_windows_session", lambda: 3)
    monkeypatch.setattr(dashboard, "_in_remote_session", lambda: True)
    with dashboard._try_lock(tmp_path / dashboard.LOCK_FILE):
        (tmp_path / dashboard.URL_FILE).write_text("http://127.0.0.1:1234/\n1", encoding="utf-8")
        code = dashboard.serve(tmp_path / "archive", tmp_path / "config.toml", state_dir=tmp_path)
    assert code == dashboard.EXIT_ALREADY_RUNNING and opened == []


def write_room(root, name, manifest, messages=None, attachments=None):
    room = root / name
    (room / "messages").mkdir(parents=True)
    (room / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    for month, text in (messages or {}).items():
        (room / "messages" / f"{month}.txt").write_text(text, encoding="utf-8")
    if attachments is not None:
        (room / "attachments.json").write_text(json.dumps(attachments), encoding="utf-8")


def test_data_stats_split_photos_videos_files_and_flag_pc_only_rooms(tmp_path):
    assert collect_data_stats(tmp_path)["rooms"] == 0
    write_room(tmp_path, "abc_방", {"id": "abc", "messageCount": 3, "firstDate": "2020-01-02", "lastDate": "2021-03-04", "lastBackupAt": "2026-11-01T10:00:00+09:00"},
               {"2020-01": "가나다"},
               {"files": {"1": {"name": "x.pdf", "size": 100}, "2": {"name": "y.hwp", "size": 50, "trashedAt": 1}},
                "media": {"3": {"name": "a.JPG", "size": 10}, "4": {"name": "b.mp4", "size": 1000}, "5": {"name": "c.gif", "size": 5}}})
    write_room(tmp_path, "pc-1_나", {"id": "pc-1", "messageCount": 2, "firstDate": "2019-05-05", "lastDate": "2022-01-01", "lastBackupAt": "2026-11-02T10:00:00+09:00"}, {"2022-01": "ab"})
    attachment_only = tmp_path / "def_첨부만"
    attachment_only.mkdir()
    (attachment_only / "attachments.json").write_text('{"files": {"6": {"name": "z.pdf", "size": 30}}}', encoding="utf-8")
    stats = collect_data_stats(tmp_path)
    assert (stats["rooms"], stats["localRooms"], stats["messages"], stats["textBytes"]) == (2, 1, 5, len("가나다".encode()) + 2)
    assert (stats["firstDate"], stats["lastDate"], stats["lastBackupAt"]) == ("2019-05-05", "2022-01-01", "2026-11-02T10:00:00+09:00")
    assert stats["photo"] == {"count": 2, "bytes": 15} and stats["video"] == {"count": 1, "bytes": 1000}  # gif는 사진
    assert stats["file"] == {"count": 3, "bytes": 180} and stats["trashed"] == 1
    assert [(room["title"], room["messages"], room["attachments"]) for room in stats["roomDetails"]] == [
        ("나", 2, 0), ("방", 3, 5), ("첨부만", None, 1),
    ]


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


def test_icon_is_served_as_an_image_only_to_a_local_host_name(server):
    _, port = server
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/icon.ico")
    resp = conn.getresponse()
    assert (resp.status, resp.getheader("Content-Type"), resp.read()[:4]) == (200, "image/x-icon", b"\x00\x00\x01\x00")
    conn.close()
    assert call(port, "GET", "/icon.ico", host="evil.example")[0] == 403


def test_a_rejected_post_is_answered_only_after_its_body_is_read(server):
    """본문을 남긴 채 응답하고 닫으면 Windows가 연결을 강제로 끊어 거절 응답(403)이 상대에게 닿지 않을 수 있다."""
    import select
    import socket

    _, port = server
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(f"POST /api/run HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 2\r\n\r\n".encode())
        assert select.select([sock], [], [], 0.3)[0] == []  # 본문이 오기 전에는 답하지 않는다
        sock.sendall(b"{}")
        response = sock.makefile("rb").read()
    assert response.startswith(b"HTTP/1.0 403 ") and "새로고침하세요" in response.decode("utf-8")  # 토큰 없는 요청이 받는 안내까지 온전히 받는다


def test_page_carries_the_token_but_scripts_do_not(server):
    dash, port = server
    assert dash.token in call(port, "GET", "/")[1]
    assert dash.token not in call(port, "GET", "/app.js")[1]


def test_run_endpoint_enforces_confirmation_and_the_catalog(server):
    dash, port = server
    run = lambda body: call(port, "POST", "/api/run", body, token=dash.token)
    assert run({"feature": "backup", "values": {}})[0] == 400  # 안내 확인 없이는 순회하지 않는다
    assert run({"feature": "rm -rf", "values": {}})[0] == 400
    assert run({"feature": "cleanup", "values": {}, "confirmed": True})[0] == 400  # 후보 승인 주소에서만 받는다
    assert run({"feature": "suggest", "values": {}})[0] == 400  # 후보 조회 전용 주소에서만 받는다
    assert run({"feature": "backup", "values": {"x": 1}, "confirmed": True})[0] == 400
    assert not dash.runner.running()
    status, data = call(port, "GET", "/api/features", token=dash.token)
    assert status == 200 and json.loads(data)["stopKey"] == "F9"


def test_dashboard_suggest_filters_local_candidates_and_returns_cleanup_csv(server):
    from kakaotalk_archive.cleanup import read_list

    dash, port = server
    for rid, title in [("abc", "=시험방"), ("def", "다른 방")]:
        write_room(dash.archive, f"{rid}_{title}", {"id": rid}, attachments={
            "files": {"1": {"name": "20200101-000000_1.pdf", "size": 5, "createdAt": 1577836800000},
                      "2": {"name": "missing.pdf", "size": 10, "createdAt": 1577836800000}},
        })
        folder = dash.archive / f"{rid}_{title}" / "files"
        folder.mkdir()
        (folder / "20200101-000000_1.pdf").write_bytes(b"12345")
    assert call(port, "POST", "/api/suggest", {})[0] == 403
    request = lambda values: call(port, "POST", "/api/suggest", values, token=dash.token)
    assert request({"room": "*"})[0] == 400
    assert request({"min_mb": "inf"})[0] == 400
    assert json.loads(request({"min_mb": "0.000006"})[1])["count"] == 0
    status, data = request({"room": "abc", "kind": "files", "older_than": "2021-01-01"})
    assert status == 200
    result = json.loads(data)
    assert result["rooms"] == [{"id": "abc", "title": "=시험방", "count": 1, "bytes": 5}]
    csv_path = dash.archive / "candidates.csv"
    csv_path.write_text(result["csv"], encoding="utf-8-sig", newline="")
    assert '"\t=시험방"' in result["csv"]
    assert read_list(csv_path) == {"abc": {"20200101-000000_1.pdf"}}
    assert dash.runner.snapshot() is None


def test_cleanup_move_keeps_the_search_conditions(server, monkeypatch, capsys):
    """화면에서 거른 조건(날짜·크기)이 옮길 파일 목록과 실제 이동 명령에 똑같이 적용되어야 한다."""
    from hashlib import sha256

    from kakaotalk_archive import cleanup

    dash, port = server
    dash.config.write_text('[cleanup]\nallow = ["abc"]\n', encoding="utf-8")
    old, new = 1577836800000, 1767225600000  # 2020-01-01, 2026-01-01
    records = {key: {"name": f"{key}.pdf", "size": size, "createdAt": created, "sha256": sha256(b"x" * size).hexdigest()}
               for key, size, created in (("target", 20, old), ("small", 5, old), ("recent", 20, new))}
    write_room(dash.archive, "abc_시험방", {"id": "abc"}, attachments={"files": records})
    (dash.archive / "abc_시험방" / "files").mkdir()
    for rec in records.values():
        (dash.archive / "abc_시험방" / "files" / rec["name"]).write_bytes(b"x" * rec["size"])
    started = []
    monkeypatch.setattr(dash.runner, "start", lambda *args: started.append(args))

    values = {"room": "abc", "older_than": "2021-01-01", "min_mb": "0.00001"}
    post = lambda path, body: json.loads(call(port, "POST", path, body, token=dash.token)[1])
    review = post("/api/cleanup/preview", values)
    assert [c["name"] for c in review["candidates"]] == ["target.pdf"]
    post("/api/cleanup/approve", {"reviewId": review["reviewId"], "confirmed": True})

    def connect(*args):
        raise cleanup.CleanupError("접속 시도")

    monkeypatch.setattr(cleanup, "open_session", connect)
    assert main(started[0][2][3:]) == 2
    assert "접속 시도" in capsys.readouterr().err  # 승인 토큰이 맞아 접속 단계까지 갔다
    assert [c["id"] for c in json.loads((dash.archive / "cleanup_plan.json").read_text(encoding="utf-8"))["candidates"]] == ["target"]


@pytest.mark.parametrize("changed", ["added", "content", "name"])
def test_dashboard_cleanup_rejects_changed_review_without_connecting(server, monkeypatch, capsys, changed):
    from hashlib import sha256

    from kakaotalk_archive import cleanup
    from kakaotalk_archive.cli import main

    dash, port = server
    dash.config.write_text('[cleanup]\nallow = ["abc"]\n', encoding="utf-8")
    records = {"1": {"name": "old.pdf", "size": 3, "createdAt": 0, "sha256": sha256(b"old").hexdigest()}}
    write_room(dash.archive, "abc_시험방", {"id": "abc"}, attachments={"files": records})
    directory = dash.archive / "abc_시험방"
    files = directory / "files"
    files.mkdir()
    (files / "old.pdf").write_bytes(b"old")
    monkeypatch.setattr(cleanup, "open_session", lambda *args: pytest.fail("변경된 후보로 접속하면 안 됨"))
    started = []
    monkeypatch.setattr(dash.runner, "start", lambda *args: started.append(args))

    def request(path, body):
        return call(port, "POST", "/api/cleanup/" + path, body, token=dash.token)

    assert request("preview", {"room": "other"})[0] == 400
    status, data = request("preview", {"room": "abc", "kind": "files"})
    assert status == 200
    review = json.loads(data)
    assert review["candidates"] == [{"name": "old.pdf", "kind": "파일", "bytes": 3}]
    assert not started and not (dash.archive / "cleanup_plan.json").exists()
    approval = {"reviewId": review["reviewId"], "confirmed": True}
    assert call(port, "POST", "/api/cleanup/approve", approval)[0] == 403
    assert request("approve", {"reviewId": approval["reviewId"]})[0] == 400
    assert request("approve", {**approval, "reviewId": "unknown"})[0] == 400
    assert not started

    if changed == "added":
        (files / "new.pdf").write_bytes(b"new")
        records["2"] = {"name": "new.pdf", "size": 3, "createdAt": 1, "sha256": sha256(b"new").hexdigest()}
    elif changed == "content":
        (files / "old.pdf").write_bytes(b"new")  # 크기는 같지만 후보에서 빠진다
    else:
        (files / "old.pdf").rename(files / "new.pdf")
        records["1"]["name"] = "new.pdf"  # ID와 해시는 같지만 검토한 이름과 달라졌다
    (directory / "attachments.json").write_text(json.dumps({"files": records}), encoding="utf-8")

    assert request("approve", approval)[0] == 200
    assert request("approve", approval)[0] == 400  # 한 번 쓴 검토 목록은 다시 승인할 수 없다
    (feature, _, command, graceful), = started
    assert (feature, graceful) == ("cleanup", False)
    assert main(command[3:]) == 2
    assert "후보와 맞지 않습니다" in capsys.readouterr().err
    assert not (dash.archive / "cleanup_plan.json").exists()


def test_pinned_rows_is_shown_from_the_config_and_saved_when_a_job_starts(server):
    dash, port = server
    dash.config.write_text("[walk]\npinned_rows = 4  # 고정\n", encoding="utf-8")
    view = json.loads(call(port, "GET", "/api/features", token=dash.token)[1])
    backup = next(f for f in view["features"] if f["id"] == "backup")
    assert next(o for o in backup["options"] if o["key"] == "pinned_rows")["default"] == 4
    unread = next(o for o in backup["options"] if o["key"] == "read_unread")
    assert unread["default"] is True and unread["warn"] == "주의"  # 기본으로 선택되고 짧은 주의 표시가 붙는다
    assert backup["tags"] == [{"text": "카카오톡 화면 조작", "warn": True}]  # 제목 옆에는 읽음 처리 태그가 없다
    assert [f["id"] for f in view["features"] if f["group"] == "backup"] == ["snapshot", "backup", "download", "verify", "schedule"]  # 백업 단계 순서

    run = lambda body: call(port, "POST", "/api/run", body, token=dash.token)
    assert run({"feature": "backup", "values": {"pinned_rows": "-1"}, "confirmed": True})[0] == 400  # 잘못된 값은 저장하지 않는다
    assert "pinned_rows = 4" in dash.config.read_text(encoding="utf-8")
    assert run({"feature": "backup", "values": {"pinned_rows": "2", "limit": "1"}, "confirmed": False})[0] == 400  # 확인 전에는 저장하지 않는다
    assert "pinned_rows = 4" in dash.config.read_text(encoding="utf-8")

    started = []  # 카카오톡을 건드리지 않도록 실제 실행은 가로챈다
    dash.runner.start = lambda feature_id, title, command, graceful, followup=None: started.append((feature_id, command, graceful))
    assert run({"feature": "backup", "values": {"pinned_rows": "2", "scope": "full", "read_unread": True}, "confirmed": True})[0] == 200
    assert "pinned_rows = 2  # 고정" in dash.config.read_text(encoding="utf-8")  # 설정 파일에 저장되고 주석은 남는다
    (feature_id, command, graceful), = started
    assert feature_id == "backup" and graceful and command[command.index("run"):] == ["run", "--yes", "--full", "--read-unread"]


def test_open_endpoint_opens_only_the_archive_folder(server):
    dash, port = server
    opened = []
    dash.opener = opened.append
    assert call(port, "POST", "/api/open", {"path": "C:/Windows"}, token=dash.token)[0] == 200  # 화면이 보낸 경로는 쓰지 않는다
    assert opened == [dash.archive]
    assert call(port, "POST", "/api/open", {}, token=dash.token[:-1] + "x")[0] == 403
    dash.archive = dash.archive / "none"
    assert call(port, "POST", "/api/open", {}, token=dash.token)[0] == 400 and len(opened) == 1
    dash.archive = dash.archive.parent
    report = lambda: call(port, "POST", "/api/open", {"target": "report"}, token=dash.token)[0]
    assert report() == 400  # 검증 전에는 보고서가 없다
    (dash.archive / "verify.md").write_text("# 검증", encoding="utf-8")
    assert report() == 200 and opened[-1] == dash.archive / "verify.md"


def test_state_carries_data_stats_once_computed(server):
    dash, port = server
    write_room(dash.archive, "abc_방", {"id": "abc", "messageCount": 1}, {"2020-01": "x"}, {"files": {}, "media": {}})
    assert wait_for(lambda: json.loads(call(port, "GET", "/api/state", token=dash.token)[1])["data"].get("rooms") == 1)


def test_followup_runs_after_a_normal_finish_but_not_after_failure_or_stop(tmp_path):
    py = lambda code: [sys.executable, "-c", code]
    runner = JobRunner(tmp_path)
    runner.start("x", "본 작업", py("print('본')"), graceful=False, followup=py("print('점검')"))
    assert runner.running()
    assert wait_for(lambda: runner.snapshot()["state"] == "done")
    job = runner.snapshot()
    assert job["exitCode"] == 0 and job["log"][0].endswith(" 본") and job["log"][-1].endswith(" 점검")

    runner.start("x", "실패", py("import sys; sys.exit(2)"), graceful=False, followup=py("print('점검')"))
    assert wait_for(lambda: runner.snapshot()["state"] == "done")
    assert runner.snapshot()["exitCode"] == 2 and not any(line.endswith(" 점검") for line in runner.snapshot()["log"])

    code = ("import sys,time,pathlib\nstop=pathlib.Path(sys.argv[1])\n"
            "while not stop.exists(): time.sleep(0.05)\nprint('정리하고 끝')")
    runner.start("x", "멈춤", [*py(code), str(tmp_path / STOP_FILE)], graceful=True, followup=py("print('점검')"))
    runner.stop()
    assert wait_for(lambda: runner.snapshot()["state"] == "done")
    job = runner.snapshot()
    assert job["exitCode"] == 0 and not job["forced"] and job["log"][-1].endswith(" 정리하고 끝")


def test_job_log_is_also_saved_to_a_file_and_old_files_are_pruned(tmp_path, monkeypatch):
    from kakaotalk_archive import jobs

    monkeypatch.setattr(jobs, "LOG_FILES_KEPT", 2)
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    for name in ("20200101-000000_a.log", "20200102-000000_a.log"):
        (log_dir / name).write_text("old", encoding="utf-8")
    runner = JobRunner(tmp_path, log_dir)
    runner.start("backup", "내보내기", [sys.executable, "-c", "print('파일에도 남김')"], graceful=False)
    assert wait_for(lambda: runner.snapshot()["state"] == "done")
    job = runner.snapshot()
    files = sorted(p.name for p in log_dir.glob("*.log"))
    assert len(files) == 2 and "20200101-000000_a.log" not in files  # 가장 오래된 것부터 지운다
    saved = (log_dir / files[-1]).read_text(encoding="utf-8")
    assert saved.rstrip().endswith("파일에도 남김") and job["logFile"] == f"logs/{files[-1]}"


def test_ping_identifies_a_running_dashboard_without_token_or_state(tmp_path):
    import threading
    import urllib.request

    dash = dashboard.Dashboard(tmp_path / "archive", tmp_path / "config.toml")
    server = dashboard._bind(dash, 18765)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_address[1]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        body = json.loads(opener.open(f"http://127.0.0.1:{port}/api/ping", timeout=5).read())
        assert body["ok"] is True and body["tool"] == "kakaotalk-archive" and set(body) == {"ok", "tool", "session"}
        with pytest.raises(urllib.error.HTTPError) as err:  # 상태는 토큰 없이 읽지 못한다
            opener.open(f"http://127.0.0.1:{port}/api/state", timeout=5)
        assert err.value.code == 403
    finally:
        server.shutdown()
        server.server_close()
