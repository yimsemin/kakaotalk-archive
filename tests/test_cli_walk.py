import json
import sys
import types
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from kakaotalk_archive import cli
from kakaotalk_archive.control import request_stop


@dataclass
class FakeWalk:
    rows: int = 10
    exported: list = field(default_factory=lambda: [Path("a")])
    skipped_unread: int = 0
    export_failures: list = field(default_factory=list)
    finished: bool = True
    stopped_by_rule: bool = False
    aborted: str = ""


@dataclass
class FakeUnread:
    exported: list = field(default_factory=lambda: [Path("u")])
    export_failures: list = field(default_factory=list)
    rounds: int = 1
    emptied: bool = True
    aborted: str = ""


@pytest.fixture
def run(tmp_path, monkeypatch):
    """화면 조작 모듈을 가짜로 바꿔 CLI 흐름만 시험한다. calls에 호출 기록이 쌓인다."""
    calls = {"walk": [], "unread": []}
    behavior = {"walk": FakeWalk(), "unread": FakeUnread()}
    fake = types.ModuleType("kakaotalk_archive.ui")

    class UiError(RuntimeError):
        pass

    def walk_and_export(inbox, limit=None, log=print, max_seconds=None, stop_rule=None, control=None):
        calls["walk"].append(stop_rule)
        if behavior.get("press_stop"):  # 사용자가 순회 도중 멈춤을 요청한 상황
            request_stop(control.archive)
            assert control.should_stop()
        return behavior["walk"]

    def read_unread_and_export(inbox, log=print, max_seconds=None, max_rooms=1000, control=None):
        calls["unread"].append(True)
        return behavior["unread"]

    def retry_and_export(inbox, titles, log=print, control=None):
        calls["retry"] = titles
        return types.SimpleNamespace(exported=[], not_found=["B"], failed=[], aborted="")

    fake.UiError, fake.walk_and_export, fake.read_unread_and_export = UiError, walk_and_export, read_unread_and_export
    fake.retry_and_export = retry_and_export
    monkeypatch.setitem(sys.modules, "kakaotalk_archive.ui", fake)
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"rooms": []}), encoding="utf-8")
    archive = tmp_path / "archive"

    def go(*extra):
        return cli.main(["--archive", str(archive), "--config", str(tmp_path / "none.toml"), "run", "--cloud", str(snap), "--yes", *extra])

    return go, calls, behavior, archive


def state(archive):
    return json.loads((archive / "walk_state.json").read_text(encoding="utf-8"))


def test_first_run_goes_to_the_end_then_next_run_stops_before_the_covered_time(run):
    go, calls, behavior, archive = run
    assert go() == 0
    assert calls["walk"][0].stop_before is None  # 기준 시각이 없으면 끝까지
    covered = datetime.fromisoformat(state(archive)["coveredThrough"])

    behavior["walk"] = FakeWalk(finished=False, stopped_by_rule=True)  # 멈춤 규칙으로 끝난 순회도 완료로 인정
    assert go() == 0
    assert calls["walk"][1].stop_before == covered - timedelta(minutes=2)
    assert datetime.fromisoformat(state(archive)["coveredThrough"]) >= covered


def test_full_ignores_covered_time_and_since_overrides_it(run):
    go, calls, behavior, archive = run
    go()
    go("--full")
    assert calls["walk"][1].stop_before is None
    go("--since", "2026-01-01")
    assert calls["walk"][2].stop_before == datetime(2026, 1, 1)


def test_incomplete_or_aborted_pass_is_not_recorded_and_exits_with_error(run):
    go, calls, behavior, archive = run
    behavior["walk"] = FakeWalk(finished=False, aborted="연속 실패")
    assert go() == 2
    assert not (archive / "walk_state.json").exists()
    behavior["walk"] = FakeWalk(finished=False)  # --limit/--max-minutes로 끊긴 순회
    assert go() == 0 and not (archive / "walk_state.json").exists()


def test_unread_flows(run, capsys):
    go, calls, behavior, archive = run
    behavior["walk"] = FakeWalk(skipped_unread=3)
    assert go() == 0 and not calls["unread"]  # 기본은 안읽음을 읽지 않고 알리기만 한다
    assert "--only-unread" in capsys.readouterr().out

    assert go("--only-unread") == 0 and len(calls["walk"]) == 1 and len(calls["unread"]) == 1  # 안읽음만
    assert go("--read-unread") == 0 and len(calls["walk"]) == 2 and len(calls["unread"]) == 2  # 일반 순회 뒤 안읽음
    out = capsys.readouterr().out
    assert "폰이나 다른 기기" in out  # 읽는 동안 다른 곳에서 읽지 말라는 안내

    behavior["unread"] = FakeUnread(emptied=False, aborted="연속 실패")
    assert go("--only-unread") == 2


def test_user_stop_skips_unread_phase_keeps_saved_exports_and_leaves_the_baseline(run):
    go, calls, behavior, archive = run
    behavior["walk"] = FakeWalk(finished=False, aborted="사용자가 멈춤")
    behavior["press_stop"] = True
    assert go("--read-unread") == 2
    assert not calls["unread"]  # 멈춘 뒤에는 안읽은 방을 열지 않는다
    assert not (archive / "walk_state.json").exists()  # 끝까지 보지 않았으므로 기준 시각을 옮기지 않는다
    progress = json.loads((archive / "progress.json").read_text(encoding="utf-8"))
    assert progress["state"] == "finished" and progress["exitCode"] == 2


def test_inbox_only_exports_without_updating_the_backup_but_records_failures(run, capsys):
    go, calls, behavior, archive = run
    behavior["walk"] = FakeWalk(export_failures=["A"])
    assert go("--inbox-only") == 0
    assert not (archive / "report.md").exists() and not (archive / "index.md").exists()  # 저장(매칭·병합)은 하지 않는다
    assert state(archive)["failed"] == ["A"]
    assert "백업은 갱신하지 않았습니다" in capsys.readouterr().out


def test_retry_failed_searches_only_recorded_names_and_keeps_unfound_ones(run):
    go, calls, behavior, archive = run
    behavior["walk"] = FakeWalk(export_failures=["A", "B", "행 7"])
    go()
    assert state(archive)["failed"] == ["A", "B", "행 7"]
    assert go("--retry-failed") == 0
    assert calls["retry"] == ["A", "B"] and len(calls["walk"]) == 1  # 순회는 하지 않고, 이름 없는 항목은 검색하지 않는다
    assert state(archive)["failed"] == ["A", "B", "행 7"]


def test_default_cloud_path_is_inside_the_archive_and_bad_config_stops_with_a_message(tmp_path, capsys):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "cloud_snapshot.json").write_text(json.dumps({"rooms": []}), encoding="utf-8")
    cfg = tmp_path / "config.toml"
    assert cli.main(["--archive", str(archive), "--config", str(cfg), "process"]) == 0  # --cloud 없이 archive 안의 스냅샷을 쓴다
    assert (archive / "report.md").exists()

    cfg.write_text("[backup]\nmod = 'all'\n", encoding="utf-8")
    assert cli.main(["--archive", str(archive), "--config", str(cfg), "process"]) == 2
    assert "알 수 없는 키" in capsys.readouterr().err


def test_verify_writes_report_and_succeeds_on_an_empty_archive(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    assert cli.main(["--archive", str(archive), "verify"]) == 0
    assert "검증 보고서" in (archive / "verify.md").read_text(encoding="utf-8")


def test_snapshot_defaults_to_a_file_inside_the_archive(tmp_path, monkeypatch):
    seen = {}

    async def fake_collect(profile, out, limit, headed=False):
        seen["out"] = out
        return {"rooms": [], "complete": True}

    monkeypatch.setattr("kakaotalk_archive.cloud.collect_snapshot", fake_collect)
    assert cli.main(["--archive", str(tmp_path / "a"), "snapshot"]) == 0
    assert seen["out"] == tmp_path / "a" / "cloud_snapshot.json"
