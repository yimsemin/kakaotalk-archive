import json

from kakaotalk_archive.agent_status import collect_agent_status
from kakaotalk_archive.cli import main


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_missing_archive_asks_user(tmp_path):
    status = collect_agent_status(tmp_path / "없음", tmp_path / "config.local.toml")
    assert status["archive_exists"] is False and status["last_success_at"] is None
    assert [n["code"] for n in status["needs_user"]] == ["archive_missing"]


def test_fresh_archive_reports_times_and_no_work(tmp_path):
    put(tmp_path / "walk_state.json", {"coveredThrough": "2026-12-15T10:51:14", "lastRun": {"startedAt": "2026-12-15T10:51:14+09:00", "stopped": False, "failed": [], "unopened": 0}})
    put(tmp_path / "verify.json", {"rooms": 10, "ok": 8, "suspect": 2, "undecidable": 0})
    (tmp_path / "index.md").write_text("# 방 목록", encoding="utf-8")
    status = collect_agent_status(tmp_path, tmp_path / "config.local.toml")
    assert status["needs_user"] == []
    assert status["last_success_at"].endswith("Z") and status["last_run"]["ok"] is True
    assert status["verify"] == {"rooms": 10, "ok": 8, "suspect": 2, "undecidable": 0}
    assert [n["code"] for n in status["notes"]] == ["verify_suspect"]
    assert status["entry"] == str(tmp_path.resolve() / "index.md")


def test_incomplete_run_and_pending_exports_need_user(tmp_path):
    put(tmp_path / "walk_state.json", {"coveredThrough": "2026-12-01T00:00:00", "lastRun": {"startedAt": "2026-12-02T00:00:00+09:00", "stopped": True, "failed": ["a"], "unopened": 1}})
    (tmp_path / "_inbox").mkdir()
    (tmp_path / "_inbox" / "방.txt").write_text("x", encoding="utf-8")
    codes = [n["code"] for n in collect_agent_status(tmp_path, tmp_path / "c.toml")["needs_user"]]
    assert codes == ["last_run_incomplete", "pending_exports"]


def test_status_command_prints_one_json_line(tmp_path, capsys):
    assert main(["--archive", str(tmp_path), "--config", str(tmp_path / "c.toml"), "status", "--json"]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and json.loads(out[0])["tool"] == "kakaotalk-archive"


def test_unfinished_run_is_not_ok(tmp_path):
    put(tmp_path / "walk_state.json", {"coveredThrough": "2026-12-01T00:00:00", "lastRun": {"startedAt": "2026-12-02T00:00:00+09:00", "stopped": False, "failed": [], "unopened": 0}})
    put(tmp_path / "progress.json", {"command": "run", "state": "running"})
    status = collect_agent_status(tmp_path, tmp_path / "c.toml")
    assert status["last_run"]["ok"] is False and status["last_run"]["error"] == "unfinished"
    assert [n["code"] for n in status["needs_user"]] == ["run_unfinished"]


def test_nonzero_exit_code_and_download_progress(tmp_path):
    put(tmp_path / "walk_state.json", {"lastRun": {"startedAt": "2026-12-02T00:00:00+09:00", "stopped": False, "failed": [], "unopened": 0}, "pending": {"unreadLeft": True}})
    put(tmp_path / "progress.json", {"command": "run", "state": "finished", "exitCode": 3, "outcome": {"kind": "aborted"}})
    status = collect_agent_status(tmp_path, tmp_path / "c.toml")
    assert status["last_run"]["ok"] is False and status["last_run"]["exit_code"] == 3 and status["last_run"]["outcome"] == "aborted"
    assert [n["code"] for n in status["notes"]] == ["walk_cut"]
    put(tmp_path / "progress.json", {"command": "download", "state": "running"})  # run의 기록이 아니면 무시
    assert collect_agent_status(tmp_path, tmp_path / "c.toml")["last_run"]["ok"] is True


def test_desktop_job_waiting_for_user_is_reported(tmp_path):
    from kakaotalk_archive.clock import now_iso

    put(tmp_path / "desktop_job.json", {"state": "waiting_user", "updatedAt": now_iso(), "message": "x"})
    status = collect_agent_status(tmp_path, tmp_path / "c.toml")
    assert status["desktop_job"]["state"] == "waiting_user"
    assert "desktop_waiting_user" in [n["code"] for n in status["needs_user"]]
    put(tmp_path / "desktop_job.json", {"state": "waiting_user", "updatedAt": "2020-01-01T00:00:00+09:00"})  # 오래된 기록은 사용자 대기로 보지 않는다
    assert "desktop_waiting_user" not in [n["code"] for n in collect_agent_status(tmp_path, tmp_path / "c.toml")["needs_user"]]
