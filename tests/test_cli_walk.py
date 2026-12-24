import json
import sys
import types
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from kakaotalk_archive.agent_status import collect_agent_status
from kakaotalk_archive import cli
from kakaotalk_archive.control import request_stop


@dataclass
class FakeWalk:
    rows: int = 10
    exported: list = field(default_factory=lambda: [Path("a")])
    skipped_unread: int = 0
    export_failures: list = field(default_factory=list)
    unopened: int = 0
    finished: bool = True
    stopped_by_rule: bool = False
    aborted: str = ""

    @property
    def failures(self):
        return len(self.export_failures) + self.unopened


@dataclass
class FakeUnread:
    exported: list = field(default_factory=lambda: [Path("u")])
    export_failures: list = field(default_factory=list)
    unopened: int = 0
    rounds: int = 1
    emptied: bool = True
    aborted: str = ""

    @property
    def failures(self):
        return len(self.export_failures) + self.unopened


@pytest.fixture
def run(tmp_path, monkeypatch):
    """화면 조작 모듈을 가짜로 바꿔 CLI 흐름만 시험한다. calls에 호출 기록이 쌓인다."""
    calls = {"walk": [], "unread": []}
    behavior = {"walk": FakeWalk(), "unread": FakeUnread()}
    fake = types.ModuleType("kakaotalk_archive.ui")

    class UiError(RuntimeError):
        pass

    class LoginRequired(UiError):
        pass

    def walk_and_export(inbox, limit=None, log=print, max_seconds=None, stop_rule=None, control=None):
        calls["walk"].append(stop_rule)
        if behavior.get("logged_out"):
            raise LoginRequired("카카오톡 메인 창을 찾지 못함")
        if behavior.get("press_stop"):  # 사용자가 순회 도중 멈춤을 요청한 상황
            request_stop(control.archive)
            assert control.should_stop()
        return behavior["walk"]

    def read_unread_and_export(inbox, log=print, max_seconds=None, max_rooms=1000, control=None):
        calls["unread"].append(True)
        return behavior["unread"]

    fake.UiError, fake.walk_and_export, fake.read_unread_and_export = UiError, walk_and_export, read_unread_and_export
    fake.LoginRequired = LoginRequired
    fake.kakaotalk_version = lambda: "26.10.0.5364"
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


def test_run_after_skipping_unread_rooms_goes_back_until_they_are_read(run):
    go, calls, behavior, archive = run
    go()
    covered = datetime.fromisoformat(state(archive)["coveredThrough"])
    behavior["walk"] = FakeWalk(skipped_unread=2)
    go()
    since = state(archive)["unreadSkippedSince"]
    assert datetime.fromisoformat(since) == covered
    assert go("--read-unread") == 0 and calls["walk"][2].stop_before == covered - timedelta(minutes=2)
    assert "unreadSkippedSince" not in state(archive)  # 건너뛴 방까지 모두 읽었다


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
    assert "coveredThrough" not in state(archive)
    behavior["walk"] = FakeWalk(finished=False)  # --limit/--max-minutes로 끊긴 순회
    assert go() == 0 and "coveredThrough" not in state(archive)


def test_unread_flows(run, capsys):
    go, calls, behavior, archive = run
    behavior["walk"] = FakeWalk(skipped_unread=3)
    assert go() == 0 and not calls["unread"]  # 기본은 안읽음을 읽지 않고 알리기만 한다
    assert "--read-unread" in capsys.readouterr().out

    assert go("--only-unread") == 0 and len(calls["walk"]) == 1 and len(calls["unread"]) == 1  # 안읽음만
    assert go("--read-unread") == 0 and len(calls["walk"]) == 2 and len(calls["unread"]) == 2  # 일반 순회 뒤 안읽음

    behavior["unread"] = FakeUnread(emptied=False, aborted="연속 실패")
    assert go("--only-unread") == 2


def test_aborted_walk_does_not_open_unread_rooms(run):
    go, calls, behavior, archive = run
    behavior["walk"] = FakeWalk(finished=False, aborted="연속 실패")
    assert go("--read-unread") == 2
    assert not calls["unread"]  # 저장이 계속 실패하는데 읽음 처리하지 않는다


def test_user_stop_skips_unread_phase_keeps_saved_exports_and_leaves_the_baseline(run):
    go, calls, behavior, archive = run
    behavior["walk"] = FakeWalk(finished=False, aborted="사용자가 멈춤")
    behavior["press_stop"] = True
    assert go("--read-unread") == 2
    assert not calls["unread"]  # 멈춘 뒤에는 안읽은 방을 열지 않는다
    assert "coveredThrough" not in state(archive)  # 끝까지 보지 않았으므로 기준 시각을 옮기지 않는다
    progress = json.loads((archive / "progress.json").read_text(encoding="utf-8"))
    assert progress["state"] == "finished" and progress["exitCode"] == 2


def test_notice_is_shown_only_when_asking_for_confirmation(run, monkeypatch, capsys):
    go, calls, behavior, archive = run
    go("--read-unread", "--limit", "3")
    out = capsys.readouterr().out
    assert "설정: 지난번 이후 · 안읽은 방도 읽기 · 최대 3방" in out and "실행 전 확인" not in out

    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert cli.main(["--archive", str(archive), "--config", "none.toml", "run", "--cloud", str(archive.parent / "snap.json"), "--read-unread"]) == 0
    out = capsys.readouterr().out
    assert "실행 전 확인" in out and "폰이나 다른 기기" in out and "휴대폰이나 다른 기기" in out


def test_inbox_only_exports_without_updating_the_backup_but_records_failures(run, capsys):
    go, calls, behavior, archive = run
    behavior["walk"] = FakeWalk(export_failures=["A"])
    assert go("--inbox-only") == 0
    assert not (archive / "report.md").exists() and not (archive / "index.md").exists()  # 저장(매칭·병합)은 하지 않는다
    assert state(archive)["lastRun"]["failed"] == ["A"]
    assert "[저장] 건너뜀 (백업은 갱신하지 않음)" in capsys.readouterr().out


def test_last_run_records_range_and_failures_and_a_new_run_clears_them(run, capsys):
    go, calls, behavior, archive = run
    go()  # 기준 시각을 먼저 만든다(기간 지정은 기준 시각보다 깊이 내려갈 때만 기준 시각을 옮긴다)
    behavior["walk"] = FakeWalk(export_failures=["A"], unopened=2)
    assert go("--since", "2026-01-01") == 0
    assert state(archive)["lastRun"] | {"startedAt": ""} == {"startedAt": "", "rangeStart": "2026-01-01", "stopped": False, "failed": ["A"], "unopened": 2}
    out = capsys.readouterr().out
    assert "저장하지 못한 방: A" in out and "run --since 2026-01-01" in out and "실패 3건(열기 2 · 저장 1)" in out
    covered = datetime.fromisoformat(state(archive)["coveredThrough"])
    assert covered > datetime.now() - timedelta(minutes=5)  # 실패가 있어도 기준 시각은 옮긴다(실패는 '지난 실행 구간'으로 다시 한다)

    behavior["walk"] = FakeWalk()  # 새로 돌리면 이전 실패는 사라진다
    assert go() == 0
    last = state(archive)["lastRun"]
    assert last["failed"] == [] and last["unopened"] == 0 and last["rangeStart"] == (covered - timedelta(minutes=2)).date().isoformat()  # 이번 구간은 지난번 기준 시각부터


def test_stopped_run_keeps_the_range_it_was_asked_to_cover(run):
    go, calls, behavior, archive = run
    behavior["walk"] = FakeWalk(finished=False, aborted="사용자가 멈춤")
    behavior["press_stop"] = True
    assert go("--since", "2026-01-01") == 2
    last = state(archive)["lastRun"]
    assert last["stopped"] is True and last["rangeStart"] == "2026-01-01"  # 멈춘 지점이 아니라 처음 정한 구간

    behavior["press_stop"] = False
    behavior["walk"] = FakeWalk()
    assert go("--since", "2026-01-01") == 0  # '지난 실행 구간'으로 다시 돌린 것과 같다
    assert state(archive)["lastRun"]["stopped"] is False


def test_only_unread_run_keeps_the_previous_range(run):
    go, calls, behavior, archive = run
    go("--since", "2026-01-01")
    assert go("--only-unread") == 0
    assert state(archive)["lastRun"]["rangeStart"] == "2026-01-01"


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


def progress(archive):
    return json.loads((archive / "progress.json").read_text(encoding="utf-8"))


def test_log_has_start_end_versions_phases_and_a_clear_normal_ending(run, capsys):
    go, calls, behavior, archive = run
    go()
    behavior["walk"] = FakeWalk(rows=28, exported=[Path("a")] * 21, skipped_unread=7, finished=False, stopped_by_rule=True, unopened=1)
    behavior["unread"] = FakeUnread(exported=[Path("u")] * 7, unopened=4, rounds=11)
    capsys.readouterr()
    assert go("--read-unread") == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    for expected in ("시작 (", "설정: 지난번 이후 · 안읽은 방도 읽기", "카카오톡 PC 버전: 26.10.0.5364",
                     "[목록 내보내기] 시작", "목록 내보내기: 방 28개 확인 완료 (내보냄 21 · 안읽어서 건너뜀 7), 실패 1건(열기 1)", "[목록 내보내기] 끝 (정상 종료 — 기준 시각 이전의 방이 연달아 나옴)",
                     "[안읽은 방 읽기] 시작", "안읽은 방 읽기 11번 시도 완료 (내보냄 7), 실패 4건(열기 4)", "[안읽은 방 읽기] 끝 (정상 종료 — 안읽음 탭이 비었음)",
                     "[저장] 시작", "[저장] 끝 (정상 종료)", "결과: 내보낸 방 28개 · 실패 5건 (목록 열지 못함 1; 안읽음 열지 못함 4)", "종료 (소요 "):
        assert any(line.startswith(expected) for line in lines), expected  # 단계의 시작·끝 줄은 짧게, 숫자 세부는 그 앞의 별도 줄에 둔다
    assert "멈춘 이유" not in out and "건너뛰었습니다" not in out
    outcome = progress(archive)["outcome"]
    assert outcome["kind"] == "ok" and outcome["text"].startswith("정상 종료 — 기준 시각 이전의 방이")


def test_outcome_kinds_for_stop_limit_and_abort(run):
    go, calls, behavior, archive = run
    behavior["walk"] = FakeWalk(finished=False)  # 최대 방 수·시간 제한
    go("--limit", "3")
    assert progress(archive)["outcome"]["kind"] == "limit"
    behavior["walk"] = FakeWalk(finished=False, aborted="방 열기·저장이 연속 5번 실패해 중단")
    go()
    assert progress(archive)["outcome"] == {"kind": "aborted", "text": "중단 — 방 열기·저장이 연속 5번 실패해 중단"}
    behavior["walk"] = FakeWalk(finished=False, aborted="사용자가 멈춤")
    behavior["press_stop"] = True
    go()
    assert progress(archive)["outcome"]["kind"] == "stopped"
    behavior["press_stop"] = False
    behavior["unread"] = FakeUnread(emptied=False, aborted="시간 제한에 도달")  # 안읽음 탭이 비지 않은 채 끝남
    behavior["walk"] = FakeWalk()
    assert go("--read-unread") == 2
    assert progress(archive)["outcome"] == {"kind": "aborted", "text": "일부 미완료 — 시간 제한에 도달"}


def test_a_missing_kakaotalk_window_is_reported_as_login_needed(run, tmp_path):
    go, calls, behavior, archive = run
    behavior["logged_out"] = True
    assert go() == 2
    assert progress(archive)["outcome"]["code"] == "kakaotalk_login"
    status = collect_agent_status(archive, tmp_path / "none.toml")
    assert status["last_run"]["error"] == "kakaotalk_login"
    assert [(n["code"], n["kind"]) for n in status["needs_user"]] == [("kakaotalk_login", "login")]


def test_a_walk_that_exported_nothing_exits_with_3(run):
    go, calls, behavior, archive = run
    behavior["walk"] = FakeWalk(exported=[])
    assert go() == 3
    assert progress(archive)["outcome"]["kind"] == "aborted"


def test_interrupted_walk_holds_exports_and_reports_the_gap(run, capsys, monkeypatch):
    go, calls, behavior, archive = run
    inbox = archive / "_inbox"
    inbox.mkdir(parents=True)
    exported = inbox / "a.txt"
    exported.write_text("x", encoding="utf-8")
    behavior["walk"] = FakeWalk(finished=False, aborted="선택 표시를 찾지 못함", exported=[exported], rows=10)
    monkeypatch.setattr("kakaotalk_archive.parser.newest_message_time_of_file", lambda path: datetime(2026, 12, 10, 9, 0))
    assert go("--since", "2026-11-19") == 2
    assert exported.exists()  # 저장하지 않고 보관한다
    assert "2026-11-19 00:00 ~ 2026-12-10 09:00" in capsys.readouterr().out
    assert state(archive)["pending"]["reached"] == "2026-12-10T09:00"

    behavior["walk"] = FakeWalk()  # 다시 끝까지 마치면 저장하고 보류 기록을 지운다
    assert go() == 0
    assert "pending" not in state(archive)


def test_user_stop_still_saves_without_asking(run):
    go, calls, behavior, archive = run
    behavior["walk"] = FakeWalk(finished=False, aborted="사용자가 멈춤")
    behavior["press_stop"] = True
    assert go() == 2
    assert "pending" not in state(archive)


def test_person_rule_adds_a_search_check_and_reports_when_it_cannot_finish(run, tmp_path):
    go, calls, behavior, archive = run
    (tmp_path / "none.toml").write_text('[backup]\nmode = "allow"\npeople = ["영희"]\ntogether = [["민수", "철수"]]\n', encoding="utf-8")
    searched = []

    def search_and_export(inbox, name, read_unread, log=print, max_seconds=None, control=None):
        searched.append((name, read_unread))
        return types.SimpleNamespace(exported=[], export_failures=[], unopened=0, failures=0, skipped_unread=0, aborted=behavior.get("search_error", ""))

    sys.modules["kakaotalk_archive.ui"].search_and_export = search_and_export
    assert go() == 0
    assert searched == [("민수", False), ("영희", False), ("철수", False)]
    assert not (archive / "_inbox" / "search.json").exists()

    searched.clear()
    behavior["search_error"] = "검색창을 찾지 못함"
    assert go() == 1
    assert len(searched) == 1  # 화면이 예상과 다르면 다음 이름은 시도하지 않는다
    assert json.loads((archive / "state.json").read_text(encoding="utf-8"))["lastSearch"]["failed"] == "검색창을 찾지 못함"


def test_missing_cloud_list_stops_before_opening_any_room(run, capsys):
    go, calls, _, archive = run
    missing = str(archive / "none.json")
    assert go("--cloud", missing) == 2 and not calls["walk"]
    assert "톡클라우드 목록 수집" in capsys.readouterr().err
    assert json.loads((archive / "progress.json").read_text(encoding="utf-8"))["outcome"]["kind"] == "aborted"
    assert go("--cloud", missing, "--inbox-only") == 0 and len(calls["walk"]) == 1  # 저장하지 않는 내보내기는 목록이 없어도 된다
    assert cli.main(["--archive", str(archive), "process"]) == 2
