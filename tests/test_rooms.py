import pytest

from kakaotalk_archive.config import ConfigError, Policy, load_policy, save_backup
from kakaotalk_archive.dashboard import Dashboard
from kakaotalk_archive.download import _select_targets
from kakaotalk_archive.features import FeatureError
from kakaotalk_archive.pipeline import process_inbox
from kakaotalk_archive.rooms import catalog, choose, included, view, write_marks
from tests.samples import BODY, HEAD, OTHER, make_inbox, read_json, write_snapshot


def test_explicit_exclusion_beats_the_person_rule_and_default():
    assert Policy().includes("a") and not Policy(exclude={"a"}).includes("a")
    only = Policy("allow", allow={"a"}, people={"영희"})
    assert only.includes("a") and only.includes("b", {"영희"}) and not only.includes("b", {"철수"})
    only.exclude = {"b"}
    assert not only.includes("b", {"영희"})
    assert not Policy(exclude={"pc-1"}).includes("cloud", aliases={"pc-1"})  # PC ID로 뺀 방은 클라우드와 맞춰져도 뺀 채다


def test_save_backup_keeps_other_settings_and_comments(tmp_path):
    path = tmp_path / "config.local.toml"
    path.write_text('[backup]\nmode = "all"  # 기본\nexclude = [\n  "old",  # 옛 방\n]\n\n[walk]\npinned_rows = 2\n', encoding="utf-8")
    save_backup(path, Policy("allow", exclude={"x"}, allow={"a", "b"}, people={'[회사] "홍"'}))
    policy = load_policy(path)
    assert (policy.mode, policy.exclude, policy.allow, policy.people, policy.pinned_rows) == ("allow", {"x"}, {"a", "b"}, {'[회사] "홍"'}, 2)
    assert "# 기본" in path.read_text(encoding="utf-8")
    save_backup(path, Policy())
    assert load_policy(path) == Policy(pinned_rows=2)


def test_person_rule_saves_only_that_persons_rooms_and_unsaved_rooms_stay_choosable(tmp_path):
    root = make_inbox(tmp_path, **{"1": HEAD + BODY, "2": "모임 카카오톡 대화\n\n" + OTHER})
    snap = write_snapshot(tmp_path, ("id1", "철수", ["a.pdf"]))
    report = process_inbox(root, snap, Policy("allow", people={"영희"}))
    saved = {title for _, title, *_ in report.saved} | {title for title, _ in report.local}
    rooms = catalog(root, snap)
    expected = {r.title for r in rooms.values() if "영희" in r.people}
    assert saved == expected and len(rooms) == 2
    assert [t for _, t in report.excluded] == sorted({r.title for r in rooms.values()} - saved)
    assert {r.title for r in rooms.values() if r.saved} == saved


def test_download_follows_the_person_rule(tmp_path):
    root = make_inbox(tmp_path, **{"1": HEAD + BODY})
    process_inbox(root, write_snapshot(tmp_path, ("id1", "철수", ["a.pdf"])), Policy())
    sender = sorted(catalog(root)["id1"].people)[0]
    lists = {"FILE": {"items": [{"hashedChatId": i, "title": t, "chatType": "DirectChat"} for i, t in (("id1", "철수"), ("id2", "민수"), ("id3", "지수"))]}}
    wanted = _select_targets(lists, None, Policy("allow", people={sender, "민수"}), None, catalog(root))  # 1:1은 방 이름이 상대 이름
    assert [r["hashedChatId"] for _, r in wanted] == ["id1", "id2"]


def test_choosing_rooms_records_ids_only_when_needed(tmp_path):
    root = make_inbox(tmp_path, **{"1": HEAD + BODY})
    snap = write_snapshot(tmp_path, ("id1", "철수", ["a.pdf"]))
    rooms = list(catalog(root, snap).values())
    policy = Policy()
    choose(policy, rooms, False)
    assert policy.exclude == {"id1"} and not view(policy, catalog(root, snap))["rooms"][0]["included"]
    choose(policy, rooms, True)
    assert not policy.exclude and not policy.allow
    policy.mode = "allow"
    choose(policy, rooms, True)
    assert policy.allow == {"id1"}


def test_dashboard_changes_selection_and_blocks_an_empty_choice(tmp_path):
    archive, config = tmp_path / "archive", tmp_path / "config.local.toml"
    archive.mkdir()
    write_snapshot(archive.parent, ("id1", "철수", [])).replace(archive / "cloud_snapshot.json")
    dash = Dashboard(archive, config)
    assert [r["id"] for r in dash.rooms()["rooms"]] == ["id1"]
    assert dash.change_rooms({"mode": "allow"})["rooms"][0]["included"] is False
    with pytest.raises(FeatureError):
        dash.start_job({"feature": "download", "values": {}})
    assert dash.change_rooms({"ids": ["id1"], "include": True})["rooms"][0]["included"]
    assert load_policy(config).allow == {"id1"}
    for bad in ({"ids": ["없는방"], "include": True}, {"addRule": [""]}, {"addRule": "영희"}, {}):
        with pytest.raises(FeatureError):
            dash.change_rooms(bad)


def test_bad_people_setting_is_reported(tmp_path):
    path = tmp_path / "config.local.toml"
    path.write_text("[backup]\npeople = [1]\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_policy(path)


def test_together_rule_needs_everyone_and_rules_are_alternatives(tmp_path):
    policy = Policy("allow", people={"지수"}, together={("민수", "철수")})
    assert policy.includes("a", {"철수", "민수"}) and policy.includes("b", {"지수"}) and not policy.includes("c", {"철수"})
    path = tmp_path / "config.local.toml"
    save_backup(path, policy)
    save_backup(path, policy)  # 묶음 목록을 다시 고쳐 써도 같다
    assert load_policy(path) == policy
    path.write_text('[backup]\ntogether = ["철수"]\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_policy(path)


def test_dashboard_accepts_a_rule_for_someone_who_never_spoke(tmp_path):
    archive, config = tmp_path / "archive", tmp_path / "config.local.toml"
    archive.mkdir()
    dash = Dashboard(archive, config)
    dash.change_rooms({"mode": "allow"})
    dash.change_rooms({"addRule": ["철수", "민수"]})
    assert [r["names"] for r in dash.change_rooms({"addRule": ["조용한 사람"]})["rules"]] == [["민수", "철수"], ["조용한 사람"]]
    assert [r["names"] for r in dash.change_rooms({"removeRule": ["민수", "철수"]})["rules"]] == [["조용한 사람"]]


def test_room_found_only_by_search_is_saved_and_reported(tmp_path):
    root = make_inbox(tmp_path, **{"1": HEAD + BODY, "2": HEAD + BODY})  # 2는 검색에서 다시 내보낸 같은 방
    write_marks(root / "_inbox", {"verified": True, "found": {"2.txt": ["조용한 사람"]}})
    snap = write_snapshot(tmp_path, ("id1", "철수", ["a.pdf"]))
    policy = Policy("allow", people={"조용한 사람"})
    report = process_inbox(root, snap, policy)
    assert report.by_search == [("철수", ["조용한 사람"])] and len(report.saved) == 1
    assert read_json(root / "state.json")["lastSearch"]["added"] == [{"title": "철수", "names": ["조용한 사람"]}]
    assert catalog(root, snap)["id1"].found == {"조용한 사람"} and included(policy, catalog(root, snap)["id1"])
    assert not list((root / "_inbox").iterdir())


def test_unfinished_search_keeps_other_rooms_until_a_later_search_succeeds(tmp_path):
    root = make_inbox(tmp_path, **{"1": HEAD + BODY})
    write_marks(root / "_inbox", {"verified": False, "error": "검색창을 찾지 못함"})
    snap = write_snapshot(tmp_path, ("id1", "철수", ["a.pdf"]))
    policy = Policy("allow", people={"조용한 사람"})
    report = process_inbox(root, snap, policy)
    assert not report.saved and len(list((root / "_unverified").glob("*.txt"))) == 1
    assert read_json(root / "state.json")["lastSearch"]["failed"] == "검색창을 찾지 못함"
    write_marks(root / "_inbox", {"verified": True, "found": {}})
    process_inbox(root, snap, policy)
    assert not list((root / "_unverified").glob("*.txt")) and not read_json(root / "state.json")["lastSearch"]["failed"]


def test_speaking_under_a_longer_display_name_is_not_reported_as_silent(tmp_path):
    root = make_inbox(tmp_path, **{"1": HEAD + BODY})
    write_marks(root / "_inbox", {"verified": True, "found": {"1.txt": ["철"]}})
    report = process_inbox(root, write_snapshot(tmp_path, ("id1", "철수", ["a.pdf"])), Policy("allow", people={"철"}))
    assert len(report.saved) == 1 and not report.by_search
