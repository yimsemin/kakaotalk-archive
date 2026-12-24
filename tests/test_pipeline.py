from kakaotalk_archive.config import Policy
from kakaotalk_archive.parser import parse_export
from kakaotalk_archive.pipeline import process_inbox
from tests.samples import BODY, HEAD, OTHER, make_inbox, read_json, write_snapshot


def test_end_to_end(tmp_path):
    root = make_inbox(tmp_path, **{"1": HEAD + BODY, "2": "모르는방 님과 카카오톡 대화\n\n" + BODY})
    snap = write_snapshot(tmp_path, ("id1", "철수", ["a.pdf"]))

    report = process_inbox(root, snap, Policy())
    assert [s[:3] for s in report.saved] == [("id1", "철수", 4)]
    assert [t for t, _ in report.local] == ["모르는방"] and not report.skipped
    local_dirs = [d for d in root.glob("pc-*") if d.is_dir()]
    assert len(local_dirs) == 1 and (local_dirs[0] / "messages" / "2024-01.txt").exists()
    assert read_json(local_dirs[0] / "manifest.json")["chatType"] is None
    assert (root / "id1_철수" / "messages" / "2024-01.txt").exists()
    manifest = read_json(root / "id1_철수" / "manifest.json")
    assert manifest["messageCount"] == 4 and manifest["firstDate"] == "2024-01-02"
    assert not any((root / "_inbox").glob("*.txt"))
    index = (root / "index.md").read_text(encoding="utf-8").splitlines()
    assert sum(1 for line in index if line.startswith("| 2024-")) == 2
    assert any("철수" in line and "id1_철수" in line for line in index)
    assert (root / "report.md").exists() and "pc" in read_json(root / "state.json")

    # 같은 내용 재처리는 새 메시지 0건, 제목이 바뀌면 폴더 이름을 맞춘다
    snap = write_snapshot(tmp_path, ("id1", "철수2", ["a.pdf"]))
    (root / "_inbox" / "3.txt").write_text(HEAD.replace("철수", "철수2") + BODY, encoding="utf-8")
    report = process_inbox(root, snap, Policy())
    assert report.saved[0][2] == 0
    assert (root / "id1_철수2" / "manifest.json").exists() and not (root / "id1_철수").exists()
    assert report.renamed_rooms == [("철수", "철수2")]


def test_policy_excludes_room_without_saving(tmp_path):
    root = make_inbox(tmp_path, **{"1": HEAD + BODY})
    report = process_inbox(root, write_snapshot(tmp_path, ("id1", "철수", ["a.pdf"])), Policy(exclude={"id1"}))
    assert report.excluded == [("id1", "철수")] and not report.saved
    assert not (root / "id1_철수").exists() and not list((root / "_inbox").glob("*.txt"))


def test_same_room_exported_twice_keeps_the_longer_one(tmp_path):
    root = make_inbox(tmp_path, **{"1": HEAD + BODY, "2": HEAD + BODY + "[철수] [오후 3:00] 늦게 온 메시지\n"})
    report = process_inbox(root, write_snapshot(tmp_path, ("id1", "철수")), Policy())
    assert [s[:3] for s in report.saved] == [("id1", "철수", 5)] and not report.local and not report.skipped
    assert report.saved[0][3] == "unique-title"


def test_local_room_is_adopted_when_cloud_match_appears(tmp_path):
    root = make_inbox(tmp_path, **{"1": HEAD + BODY})
    process_inbox(root, write_snapshot(tmp_path, name="empty.json"), Policy())
    assert len(list(root.glob("pc-*"))) == 1

    snap = write_snapshot(tmp_path, ("id1", "철수", ["a.pdf"]))
    (root / "_inbox" / "1.txt").write_text(HEAD + BODY + "[철수] [오후 3:00] 새 메시지\n", encoding="utf-8")
    report = process_inbox(root, snap, Policy())
    assert report.saved[0][2] == 1  # 옮겨 온 4건은 새 메시지가 아니다
    assert not list(root.glob("pc-*")) and (root / "id1_철수").is_dir()
    assert read_json(root / "id1_철수" / "manifest.json")["messageCount"] == 5


def test_empty_or_join_leave_only_rooms_are_skipped_not_saved(tmp_path):
    head = "저장한 날짜 : 2024-03-01 10:00:00\n"
    left = "\n--------------- 2019년 12월 13일 금요일 ---------------\n김성결님이 나갔습니다.\n"
    root = make_inbox(tmp_path, **{"1": "빈방 님과 카카오톡 대화\n" + head, "2": "스태프방 님과 카카오톡 대화\n" + head + left})
    report = process_inbox(root, write_snapshot(tmp_path), Policy())
    assert sorted(report.empty) == ["빈방", "스태프방"] and not report.local and not report.skipped
    assert not list(root.glob("pc-*")) and not list((root / "_inbox").glob("*.txt"))


def test_two_pc_rooms_with_the_same_first_messages_are_not_mixed(tmp_path):
    root = make_inbox(tmp_path, **{"1": "방A 님과 카카오톡 대화\n\n" + BODY, "2": "방B 님과 카카오톡 대화\n\n" + BODY})
    report = process_inbox(root, write_snapshot(tmp_path), Policy())
    assert len(report.local) == 1 and [t for t, _ in report.skipped] == ["방B"]  # 구분할 수 없으면 두 번째는 저장하지 않고 알린다


def test_same_title_room_seen_in_a_later_run_does_not_duplicate_earlier_match(tmp_path):
    root = make_inbox(tmp_path, **{"1": HEAD + BODY})
    snap = write_snapshot(tmp_path, ("c1", "철수"))
    assert process_inbox(root, snap, Policy()).saved[0][3] == "unique-title"  # 1차 순회: 이 이름의 방은 하나만 보인다

    (root / "_inbox" / "1.txt").write_text(HEAD + BODY, encoding="utf-8")  # 2차 순회: 같은 이름의 다른 방이 나타난다
    (root / "_inbox" / "2.txt").write_text(HEAD + OTHER, encoding="utf-8")
    report = process_inbox(root, snap, Policy())

    assert [s[:3] for s in report.saved] == [("c1", "철수", 0)]  # 처음 정한 방을 그대로 쓰고 중복 폴더를 만들지 않는다
    assert len(list(root.glob("pc-*"))) == 1  # 새 방만 PC ID로 저장
    assert [t for t, _ in report.uncertain] == ["철수"] and report.uncertain[0][1].startswith("pc-")
    assert read_json(root / "c1_철수" / "manifest.json")["messageCount"] == 4


def test_user_match_override_wins_and_none_keeps_room_local(tmp_path):
    local_id = parse_export(HEAD + BODY).local_id
    snap = write_snapshot(tmp_path, ("c1", "철수"), ("c2", "다른 이름"))

    root = make_inbox(tmp_path, **{"1": HEAD + BODY})
    report = process_inbox(root, snap, Policy(match={local_id: "c2"}))  # 이름이 달라도 사용자가 정한 방으로 간다
    assert report.saved[0][0] == "c2" and report.saved[0][3] == "config"
    assert (root / "c2_다른 이름").is_dir()

    root2 = tmp_path / "archive2"
    (root2 / "_inbox").mkdir(parents=True)
    (root2 / "_inbox" / "1.txt").write_text(HEAD + BODY, encoding="utf-8")
    report = process_inbox(root2, snap, Policy(match={local_id: "none"}))  # 클라우드와 이름이 같아도 PC 전용으로 고정
    assert report.local and not report.saved and len(list(root2.glob("pc-*"))) == 1


def test_two_pc_rooms_matching_one_cloud_room_are_kept_apart(tmp_path):
    other = "철수 님과 카카오톡 대화\n\n--------------- 2025년 5월 6일 화요일 ---------------\n[영희] [오전 7:00] 파일: a.pdf\n"
    root = make_inbox(tmp_path, **{"1": HEAD + BODY, "2": other})
    report = process_inbox(root, write_snapshot(tmp_path, ("c1", "철수", ["a.pdf"])), Policy())  # 둘 다 첨부 파일명으로 c1에 맞는다
    assert not report.saved and len(report.local) == 2 and all("여러 PC 방" in reason for _, reason in report.local)
    assert not (root / "c1_철수").exists() and len(list(root.glob("pc-*"))) == 2


def test_new_room_exported_twice_on_its_first_day_is_saved_once(tmp_path):
    first = HEAD + "--------------- 2024년 1월 2일 화요일 ---------------\n[철수] [오전 9:05] 하나\n[나] [오전 9:06] 둘\n[철수] [오전 9:07] 셋\n"
    root = make_inbox(tmp_path, **{"1": first, "2": first + "[나] [오전 9:08] 넷\n"})
    report = process_inbox(root, write_snapshot(tmp_path, ("id1", "철수")), Policy())
    assert {s[0] for s in report.saved} == {"id1"} and not report.local and not list(root.glob("pc-*"))
    assert read_json(root / "id1_철수" / "manifest.json")["messageCount"] == 4
