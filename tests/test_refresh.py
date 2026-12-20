import asyncio
import json

import pytest

from kakaotalk_archive import refresh as rf
from kakaotalk_archive.agent_status import collect_agent_status
from kakaotalk_archive.cloud import CloudError
from kakaotalk_archive.joblog import JobRecorder


def make(tmp_path, mode="full", method="direct", codes=None, raises=None):
    flow = rf.Refresh(rf.RefreshOptions(tmp_path, tmp_path / "c.toml", tmp_path / "profile", mode, method), JobRecorder(tmp_path, "refresh", lambda _: None))
    codes, calls = codes or {}, []

    def stage(name):
        async def run():
            calls.append(name)
            if raises and raises[0] == name:
                raise raises[1]
            return codes.get(name, 0)
        return run

    for name in ("snapshot", "run", "save", "download", "verify"):
        setattr(flow, f"_{name}", stage(name))
    return flow, calls


def job(tmp_path):
    return json.loads((tmp_path / "job.json").read_text(encoding="utf-8"))


def test_full_runs_all_stages_in_order_and_finishes(tmp_path):
    flow, calls = make(tmp_path)
    assert asyncio.run(flow.execute()) == 0
    assert calls == ["snapshot", "run", "download", "verify"]
    assert job(tmp_path)["state"] == "finished" and job(tmp_path)["stage_total"] == 4
    assert "단계 4/4" in (tmp_path / "job.log").read_text(encoding="utf-8")


def test_text_mode_reuses_a_fresh_snapshot_and_skips_download(tmp_path):
    flow, calls = make(tmp_path, "text")
    assert flow.plan() == ["snapshot", "run", "verify"]  # 스냅샷이 없으면 수집한다
    (tmp_path / "cloud_snapshot.json").write_text("{}", encoding="utf-8")
    assert flow.plan() == ["run", "verify"]


def test_stage_stop_aborts_and_names_the_stage(tmp_path):
    flow, calls = make(tmp_path, codes={"run": 2})
    assert asyncio.run(flow.execute()) == 2
    assert calls == ["snapshot", "run"]  # 이후 단계는 실행하지 않는다
    data = job(tmp_path)
    assert data["state"] == "failed" and "카카오톡 대화 내보내기·저장 단계에서 멈췄습니다" in data["message"] and data["exit_code"] == 2


def test_cloud_error_stops_at_login_stage_with_reason(tmp_path):
    flow, _ = make(tmp_path, raises=("snapshot", CloudError("톡클라우드에 로그인되어 있지 않습니다")))
    assert asyncio.run(flow.execute()) == 2
    assert "톡클라우드 목록 수집 단계에서 멈췄습니다: 톡클라우드에 로그인되어 있지 않습니다" in job(tmp_path)["message"]


@pytest.mark.parametrize("codes, expected", [
    ({"run": 0, "download": 1}, 1), ({"run": 3}, 3), ({"verify": 1}, 0), ({"run": 1, "verify": 1}, 1), ({"download": 2, "run": 3}, 2),
])
def test_final_code(codes, expected):
    assert rf.final_code(codes) == expected


def test_user_cancel_in_desktop_is_stopped_not_failed(tmp_path):
    (tmp_path / "desktop_job.json").write_text(json.dumps({"state": "failed", "message": "사용자가 취소했습니다."}), encoding="utf-8")
    flow, _ = make(tmp_path, method="desktop", codes={"run": 2})
    assert asyncio.run(flow.execute()) == 2 and job(tmp_path)["state"] == "stopped"


def test_precautions_separate_consent_and_method():
    desktop, direct = rf.precautions("desktop"), rf.precautions("direct")
    assert any(p["consent"] and p["message"] == "이 화면의 카카오톡이 로그아웃됩니다." for p in desktop)
    assert any(p["step"] == "run" and "최소화" in p["message"] for p in desktop)
    assert any(p["consent"] and "사용할 수 없습니다" in p["message"] for p in direct) and not any("로그아웃" in p["message"] for p in direct)
    assert all(set(p) == {"step", "message", "consent"} for p in desktop + direct)


def test_read_unread_notice_appears_only_when_the_option_is_on():
    assert not any("읽음" in p["message"] for p in rf.precautions("direct"))
    on = rf.precautions("direct", read_unread=True)
    assert [p["message"] for p in on if "읽음" in p["message"]] == ["안읽은 방도 열어서 읽음 처리됩니다."] and all(p["consent"] for p in on if "읽음" in p["message"])


def test_files_mode_has_no_conversation_notices():
    assert [p["step"] for p in rf.precautions("desktop", "files", True)] == ["start"]  # 로그인 안내뿐


def test_modes_plan_incremental_stages(tmp_path):
    def plan(mode):
        return make(tmp_path, mode)[0].plan()

    assert plan("files") == ["snapshot", "download", "verify"]  # 대화를 내보내지 않는다
    assert plan("full") == ["snapshot", "run", "download", "verify"]
    assert plan("text") == ["snapshot", "run", "verify"]


def test_files_mode_keeps_one_login_and_run_gets_read_unread(tmp_path, monkeypatch):
    flow, calls = make(tmp_path, "files")
    assert asyncio.run(flow.execute()) == 0 and calls == ["snapshot", "download", "verify"]
    spawned = []

    async def spawn(argv, new_console=False):
        spawned.append(argv)
        return 0

    for method, tail in (("direct", ["run", "--yes", "--read-unread"]), ("desktop", ["desktop", "--run", "--", "--read-unread"])):
        flow = rf.Refresh(rf.RefreshOptions(tmp_path, tmp_path / "c.toml", tmp_path / "p", "text", method, True), JobRecorder(tmp_path, "refresh", lambda _: None))
        flow._spawn = spawn
        flow._run_desktop = spawn  # 실제 분리 데스크톱을 열지 않는다
        asyncio.run(flow._run())
        assert spawned[-1][-len(tail):] == tail
    flow = rf.Refresh(rf.RefreshOptions(tmp_path, tmp_path / "c.toml", tmp_path / "p", "text", "direct"), JobRecorder(tmp_path, "refresh", lambda _: None))
    flow._spawn = spawn
    asyncio.run(flow._run())
    assert "--read-unread" not in spawned[-1]  # 기본은 안읽은 방을 열지 않는다


def test_method_can_be_pinned_regardless_of_auto():
    assert rf.choose_method("direct") == "direct" and rf.choose_method("desktop") == "desktop"


def test_status_reports_running_job_waiting_for_login_then_clears(tmp_path):
    rec = JobRecorder(tmp_path, "refresh", lambda _: None)
    rec.start()
    rec.stage("snapshot", "톡클라우드 목록 수집", 1, 4)
    rec.wait("cloud_login", "login", "Chrome 창에서 톡클라우드에 로그인하세요")
    status = collect_agent_status(tmp_path, tmp_path / "c.toml")
    wait = next(n for n in status["needs_user"] if n["code"] == "cloud_login")
    assert wait["kind"] == "login" and wait["since"]
    assert status["job"]["state"] == "waiting_user" and status["job"]["stage"] == "snapshot" and status["log_file"].endswith("job.log")
    assert status["precautions"] and status["refresh_method"] in ("desktop", "direct")
    rec.clear_wait()
    status = collect_agent_status(tmp_path, tmp_path / "c.toml")
    assert status["job"]["state"] == "running" and not [n for n in status["needs_user"] if n["code"] == "cloud_login"]


def test_status_marks_silent_job_as_failed(tmp_path):
    (tmp_path / "job.json").write_text(json.dumps({"id": "x", "kind": "refresh", "state": "running", "updated_at": "2020-01-01T00:00:00+09:00", "waiting": []}), encoding="utf-8")
    assert collect_agent_status(tmp_path, tmp_path / "c.toml")["job"]["state"] == "failed"


def test_status_derives_job_from_plain_command_and_has_no_job_when_idle(tmp_path):
    assert collect_agent_status(tmp_path, tmp_path / "c.toml")["job"] is None
    (tmp_path / "progress.json").write_text(json.dumps({"command": "download", "state": "finished", "exitCode": 0, "startedAt": "2026-12-20T10:00:00+09:00", "updatedAt": "2026-12-20T10:05:00+09:00",
                                                       "phase": "download", "download": {"checked": 3, "total": 3}}), encoding="utf-8")
    job_ = collect_agent_status(tmp_path, tmp_path / "c.toml")["job"]
    assert job_["kind"] == "download" and job_["state"] == "finished" and (job_["done"], job_["total"]) == (3, 3)


def test_desktop_runs_snapshot_and_export_at_the_same_time_then_saves(tmp_path):
    flow, calls = make(tmp_path, "full", "desktop")
    started = []

    async def snapshot():
        started.append("snapshot")
        for _ in range(50):  # 내보내기가 시작할 때까지 끝나지 않는다: 동시에 도는 것을 증명한다
            if "run" in started:
                break
            await asyncio.sleep(0.01)
        calls.append("snapshot")
        return 0

    async def run():
        started.append("run")
        calls.append("run")
        return 0

    flow._snapshot, flow._run = snapshot, run
    assert flow.plan() == ["snapshot", "run", "save", "download", "verify"]
    assert asyncio.run(flow.execute()) == 0
    assert set(started) == {"snapshot", "run"} and "run" in started[:2] and calls[-3:] == ["save", "download", "verify"]
    data = job(tmp_path)
    assert data["state"] == "finished" and data["parallel"] is True


def test_parallel_waits_are_both_reported_and_run_stage_ends_when_run_ends(tmp_path):
    rec = JobRecorder(tmp_path, "refresh", lambda _: None)
    rec.start()
    rec.set_stages([("snapshot", "톡클라우드 목록 수집"), ("run", "카카오톡 대화 내보내기·저장")], 1, 5)
    rec.wait("cloud_login", "login", "Chrome 창에서 로그인하세요.")
    (tmp_path / "desktop_job.json").write_text(json.dumps({"state": "waiting_user", "updatedAt": __import__("kakaotalk_archive.clock", fromlist=["now_iso"]).now_iso()}), encoding="utf-8")
    status = collect_agent_status(tmp_path, tmp_path / "c.toml")
    assert {n["kind"] for n in status["needs_user"] if n["since"]} == {"login", "enter"}
    assert status["job"]["active_stages"] == ["snapshot", "run"] and status["job"]["state"] == "waiting_user"
    rec.clear_wait("cloud_login")
    rec.stage_done("run", {"snapshot": "a", "run": "b"})  # 내보내기가 끝나면 '분리 데스크톱 창을 닫지 마세요' 단계에서 벗어난다
    assert collect_agent_status(tmp_path, tmp_path / "c.toml")["job"]["active_stages"] == ["snapshot"]
