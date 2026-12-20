"""status --json의 규격을 고정하는 시험(골든). 이 시험이 실패하면 이 출력을 읽는 프로그램이 깨질 수 있다.
항목을 더하는 것은 같은 schema 안에서 허용되지만, 이 시험의 목록도 함께 고쳐야 한다. 이름 변경·삭제·뜻 변경은 schema를 올린다."""
import json

import pytest

from kakaotalk_archive.agent_status import CAPABILITIES, SCHEMA, collect_agent_status
from kakaotalk_archive.cli import main
from kakaotalk_archive.joblog import JobRecorder

TOP = {"schema": int, "tool": str, "version": str, "configured": bool, "entry": (str, type(None)), "archive_dir": str, "archive_exists": bool,
       "last_success_at": (str, type(None)), "last_run": (dict, type(None)), "needs_user": list, "notes": list, "steps": dict,
       "verify": (dict, type(None)), "desktop_job": (dict, type(None)), "job": (dict, type(None)), "log_file": (str, type(None)),
       "capabilities": list, "precautions": list, "option_precautions": dict, "refresh_method": (str, type(None)), "pending_exports": int, "cleanup_allowed_rooms": int}
STEPS = {"snapshot_at", "download_at", "verify_at", "covered_through"}
NEED = {"code", "message", "kind", "since"}
JOB = {"id", "kind", "state", "stage", "stage_label", "active_stages", "done", "total", "unit", "started_at", "updated_at", "message", "exit_code"}
LAST_RUN = {"at", "ok", "error", "failed_rooms", "exit_code", "outcome"}
PRECAUTION = {"step", "message", "consent"}
REQUIRED_CAPABILITIES = {"status", "refresh", "desktop_run", "job", "precautions", "cleanup_list", "cleanup_approve"}


def check_shape(status):
    assert set(status) == set(TOP)
    for key, kinds in TOP.items():
        assert isinstance(status[key], kinds), key
    assert status["schema"] == SCHEMA == 1
    assert set(status["steps"]) == STEPS
    assert all(set(n) == NEED and n["kind"] in {"login", "enter", "password", "approve", "other"} for n in status["needs_user"] + status["notes"] if "kind" in n)
    assert all(set(p) == PRECAUTION and isinstance(p["consent"], bool) for p in status["precautions"])
    assert set(status["option_precautions"]) <= {"read_unread"} and all(set(p) == PRECAUTION for ps in status["option_precautions"].values() for p in ps)
    assert REQUIRED_CAPABILITIES <= set(status["capabilities"]) and set(status["capabilities"]) == set(CAPABILITIES)
    if status["job"]:
        assert set(status["job"]) == JOB and status["job"]["state"] in {"running", "waiting_user", "finished", "failed", "stopped"}
    if status["last_run"]:
        assert set(status["last_run"]) == LAST_RUN


def test_empty_and_missing_archives_keep_the_same_shape(tmp_path):
    check_shape(collect_agent_status(tmp_path / "없음", tmp_path / "c.toml"))
    check_shape(collect_agent_status(tmp_path, tmp_path / "c.toml"))


def test_populated_archive_keeps_the_same_shape(tmp_path):
    (tmp_path / "walk_state.json").write_text(json.dumps({"coveredThrough": "2026-12-15T10:51:14", "lastRun": {"startedAt": "2026-12-15T10:51:14+09:00", "stopped": False, "failed": [], "unopened": 0}}), encoding="utf-8")
    (tmp_path / "verify.json").write_text(json.dumps({"rooms": 3, "ok": 2, "suspect": 1, "undecidable": 0}), encoding="utf-8")
    (tmp_path / "index.md").write_text("# 방 목록", encoding="utf-8")
    rec = JobRecorder(tmp_path, "refresh", lambda _: None)
    rec.start()
    rec.stage("snapshot", "톡클라우드 목록 수집", 1, 4)
    rec.wait("cloud_login", "login", "Chrome 창에서 톡클라우드에 로그인하세요")
    status = collect_agent_status(tmp_path, tmp_path / "c.toml")
    check_shape(status)
    assert status["job"]["state"] == "waiting_user" and status["needs_user"][0]["since"] is not None


def test_status_command_json_line_and_schema_option(tmp_path, capsys):
    base = ["--archive", str(tmp_path), "--config", str(tmp_path / "c.toml"), "status", "--json"]
    assert main(base + ["--schema", "1"]) == 0
    check_shape(json.loads(capsys.readouterr().out.strip()))
    assert main(base + ["--schema", "9"]) == 2  # 지원하지 않는 번호는 다른 규격으로 속이지 않고 거절한다


@pytest.mark.parametrize("name", sorted(REQUIRED_CAPABILITIES))
def test_required_capability_names_are_never_removed(name):
    assert name in CAPABILITIES
