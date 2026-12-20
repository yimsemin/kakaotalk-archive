import os

import pytest

from kakaotalk_archive import dashboard, location
from kakaotalk_archive.cli import main
from kakaotalk_archive.config import ConfigError, load_policy
from kakaotalk_archive.dashboard import Dashboard
from kakaotalk_archive.features import FeatureError
from kakaotalk_archive.location import LocationError, archive_path, move_backup, plan_change, use_folder

from test_dashboard import wait_for


@pytest.fixture
def project(tmp_path, monkeypatch):
    """프로그램 폴더(root) 안에 백업(archive)과 설정 파일이 있는 처음 상태."""
    root = tmp_path / "project"
    room = root / "archive" / "abc_방" / "files"
    room.mkdir(parents=True)
    (room.parent / "manifest.json").write_text('{"id": "abc", "title": "방", "messageCount": 0}', encoding="utf-8")
    (room / "a.pdf").write_bytes(b"data")
    os.utime(room / "a.pdf", (1_600_000_000, 1_600_000_000))
    config = root / "config.local.toml"
    config.write_text('[walk]\npinned_rows = 2  # 고정\n', encoding="utf-8")
    monkeypatch.chdir(root)
    return root, config


def assert_moved(root, config, target):
    moved = target / "abc_방" / "files" / "a.pdf"
    assert moved.read_bytes() == b"data" and moved.stat().st_mtime == 1_600_000_000  # 올라온 시각으로 맞춘 수정 시각 유지
    assert not (root / "archive").exists()
    assert archive_path(config) == target
    assert load_policy(config).pinned_rows == 2 and "# 고정" in config.read_text(encoding="utf-8")


@pytest.mark.parametrize("same_drive", [True, False])
def test_move_takes_the_backup_and_the_setting_to_the_new_folder(project, tmp_path, monkeypatch, same_drive):
    root, config = project
    monkeypatch.setattr(location, "_same_drive", lambda *paths: same_drive)
    target = tmp_path / "새 위치"
    move_backup(config, plan_change(config, target, root), log=lambda line: None, root=root)
    assert_moved(root, config, target)
    assert not target.with_name(target.name + ".moving").exists()


def test_a_failed_copy_keeps_the_original_and_the_setting(project, tmp_path, monkeypatch):
    root, config = project
    monkeypatch.setattr(location, "_same_drive", lambda *paths: False)
    monkeypatch.setattr(location, "_digest", lambda path: b"broken")
    target = tmp_path / "새 위치"
    with pytest.raises(LocationError):
        move_backup(config, plan_change(config, target, root), log=lambda line: None, root=root)
    assert (root / "archive" / "abc_방" / "files" / "a.pdf").read_bytes() == b"data"
    assert not target.exists() and not target.with_name(target.name + ".moving").exists()
    assert load_policy(config).archive == ""


def test_an_interrupted_copy_is_redone_but_an_unknown_folder_is_not_touched(project, tmp_path, monkeypatch):
    root, config = project
    monkeypatch.setattr(location, "_same_drive", lambda *paths: False)
    target = tmp_path / "새 위치"
    staging = target.with_name(target.name + ".moving")
    staging.mkdir()
    (staging / "남의 파일").write_text("x", encoding="utf-8")
    with pytest.raises(LocationError):
        move_backup(config, plan_change(config, target, root), log=lambda line: None, root=root)
    assert (staging / "남의 파일").exists()

    (staging / location.STAGING_MARK).touch()  # 이 도구가 만들다 멈춘 복사본
    move_backup(config, plan_change(config, target, root), log=lambda line: None, root=root)
    assert_moved(root, config, target)
    assert not (target / "남의 파일").exists()


def test_the_target_depends_on_what_the_chosen_folder_holds(project, tmp_path):
    root, config = project
    documents = tmp_path / "문서"
    documents.mkdir()
    (documents / "이력서.txt").write_text("x", encoding="utf-8")
    plan = plan_change(config, documents, root)
    assert plan.target == documents / location.SUBFOLDER and plan.subfolder and plan.can_move

    other = tmp_path / "외장" / "백업"
    (other / "_inbox").mkdir(parents=True)
    plan = plan_change(config, other, root)
    assert plan.target == other and plan.existing_backup and not plan.can_move  # 백업끼리는 합치거나 덮어쓰지 않는다
    with pytest.raises(LocationError):
        move_backup(config, plan, root=root)

    for bad in (root / "archive", root / "archive" / "안쪽", root / "docs", tmp_path / "문서" / "이력서.txt"):
        with pytest.raises(LocationError):
            plan_change(config, bad, root)


def test_a_missing_custom_folder_stops_instead_of_starting_an_empty_backup(project, tmp_path, capsys):
    root, config = project
    gone = tmp_path / "뺀 드라이브"
    use_folder(config, plan_change(config, gone, root), root)
    gone.rmdir()
    with pytest.raises(LocationError):
        archive_path(config)
    assert main(["--config", str(config), "verify"]) == 2
    assert "백업 폴더를 찾을 수 없습니다" in capsys.readouterr().err and not gone.exists()

    use_folder(config, plan_change(config, root / "archive", root), root)  # 다시 지정하면 풀린다
    assert load_policy(config).archive == "archive"  # 프로그램 폴더를 옮겨도 따라가게 상대 경로


def test_folder_command_asks_to_choose_before_leaving_a_backup_behind(project, tmp_path, capsys):
    root, config = project
    target = tmp_path / "new"
    assert main(["folder", str(target)]) == 1 and load_policy(config).archive == ""
    assert "--move" in capsys.readouterr().out
    assert main(["folder", str(target), "--move"]) == 0
    assert_moved(root, config, target)
    capsys.readouterr()
    assert main(["folder"]) == 0 and str(target) in capsys.readouterr().out
    assert main(["verify"]) == 0 and (target / "verify.md").exists()  # 다른 명령도 새 폴더를 쓴다


def test_dashboard_changes_the_folder_only_as_reviewed_and_follows_it(project, tmp_path, monkeypatch):
    root, config = project
    monkeypatch.setenv("PYTHONPATH", str(location.ROOT))  # 작업 프로세스는 임시 프로젝트 폴더에서 돈다
    monkeypatch.setattr(dashboard, "LOG_DIR", tmp_path / "logs")
    dash = Dashboard(None, config)
    target = tmp_path / "new"
    dash.picker = lambda initial: target
    with pytest.raises(FeatureError):
        dash.change_folder({"planId": None, "action": "move"})
    plan = dash.choose_folder()
    assert [a["id"] for a in plan["actions"]] == ["move", "keep"] and plan["path"] == str(target)
    with pytest.raises(FeatureError):
        dash.change_folder({"planId": "other", "action": "move"})

    dash.change_folder({"planId": plan["planId"], "action": "move"})  # 하위 프로세스가 옮긴다
    assert wait_for(lambda: dash.runner.snapshot()["state"] == "done", timeout=30)
    assert dash.state()["folder"] == {"path": str(target), "error": "", "changeable": True}
    assert dash.archive == target and dash.runner.archive == target and dash.stats.archive == target
    assert (target / "abc_방" / "files" / "a.pdf").exists() and dash.runner.snapshot()["exitCode"] == 0

    assert wait_for(lambda: not dash.stats._busy)  # 현황 집계가 파일을 읽는 동안에는 이름을 바꿀 수 없다
    target.rename(tmp_path / "elsewhere")
    assert "찾을 수 없습니다" in dash.state()["folder"]["error"]
    with pytest.raises(FeatureError):
        dash.start_job({"feature": "verify"})


def test_dashboard_with_a_fixed_archive_cannot_change_it(tmp_path):
    with pytest.raises(FeatureError):
        Dashboard(tmp_path, tmp_path / "config.toml").choose_folder()


def test_a_wrong_archive_setting_is_reported(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("[archive]\npath = 1\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_policy(config)
