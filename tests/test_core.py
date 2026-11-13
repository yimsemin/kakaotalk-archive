import json

from kakaotalk_archive.matcher import CloudRoom, match_room
from kakaotalk_archive.naming import folder_name
from kakaotalk_archive.parser import merge, parse_export, render_months
from kakaotalk_archive.pipeline import Policy, process_inbox

SEP1 = "--------------- 2024년 1월 2일 화요일 ---------------"
SEP2 = "--------------- 2024년 2월 3일 토요일 ---------------"
HEAD = "철수 님과 카카오톡 대화\n저장한 날짜 : 2024-03-01 10:00:00\n\n"
BODY = f"""{SEP1}
[철수] [오전 9:05] 안녕
[나] [오전 9:06] 여러 줄
둘째 줄
[철수] [오후 1:00] 파일: a.pdf
영희님이 들어왔습니다.
{SEP2}
[나] [오후 2:00] 사진
"""


def test_parse_structure():
    ex = parse_export(HEAD + BODY)
    assert ex.title == "철수" and ex.saved_at == "2024-03-01 10:00:00"
    assert list(ex.days) == ["2024-01-02", "2024-02-03"]
    msgs = ex.days["2024-01-02"].messages
    assert msgs[1].lines == ("여러 줄", "둘째 줄")
    assert len(msgs) == 3
    assert ex.attachment_names == {"a.pdf"}


def test_system_line_is_continuation_of_previous_message():
    # 헤더 형식이 아닌 줄은 앞 메시지의 이어진 줄로 읽는다(여러 줄 메시지와 구분할 수 없음)
    ex = parse_export(BODY)
    msgs = ex.days["2024-01-02"].messages
    assert msgs[2].lines == ("파일: a.pdf", "영희님이 들어왔습니다.")


def test_fake_separator_without_weekday_is_body():
    ex = parse_export(f"{SEP1}\n[a] [오전 9:00] x\n--------------- 2024년 1월 3일 ---------------\n")
    assert list(ex.days) == ["2024-01-02"]


def test_render_roundtrip():
    ex = parse_export(HEAD + BODY)
    text = "".join(render_months(ex).values())
    assert text == BODY
    assert parse_export(text).days["2024-01-02"].messages == ex.days["2024-01-02"].messages


def test_merge_keeps_both_sides_and_is_idempotent():
    old = parse_export(f"{SEP1}\n[a] [오전 9:00] 하나\n[a] [오전 9:01] 둘\n")
    new = parse_export(f"{SEP1}\n[a] [오전 9:01] 둘\n[a] [오전 9:02] 셋\n{SEP2}\n[a] [오전 8:00] 다음날\n")
    merged = merge(old, new)
    assert [m.lines[0] for m in merged.days["2024-01-02"].messages] == ["하나", "둘", "셋"]
    assert merged.message_count == 4
    assert merge(merged, new).message_count == 4


def test_merge_keeps_duplicate_identical_messages():
    one = parse_export(f"{SEP1}\n[a] [오전 9:00] ㅋ\n[a] [오전 9:00] ㅋ\n")
    assert merge(one, one).message_count == 2


def test_folder_name_sanitizes():
    assert folder_name("abc", 'a/b:c?') == "abc_a_b_c_"
    assert folder_name("abc", "CON") == "abc__CON"
    assert folder_name("abc", " . ") == "abc_제목없음"
    assert len(folder_name("x" * 32, "가" * 200)) == 32 + 1 + 60


def room(i, title, files=(), t="MultiChat"):
    return CloudRoom(i, title, t, frozenset(files))


def test_match_by_files_separates_same_title():
    cloud = [room("1", "모임", ["a"]), room("2", "모임", ["b", "c"])]
    assert match_room("모임", {"b"}, cloud, 2).room.id == "2"
    assert match_room("모임", {"a", "b"}, cloud, 2).room is None  # 겹침이 같으면 구분 불가
    assert match_room("모임", set(), cloud, 2).room is None


def test_match_unique_title_without_files_and_failures():
    cloud = [room("1", "혼자")]
    m = match_room("혼자", set(), cloud, 1)
    assert m.room.id == "1" and m.evidence == "unique-title"
    assert match_room("혼자", set(), cloud, 2).room is None  # PC에 같은 이름이 둘
    assert match_room("없음", set(), cloud, 1).room is None
    assert match_room("혼자", {"x"}, [room("1", "혼자", ["y"])], 1).room is None  # 파일명 불일치


def test_pipeline_end_to_end(tmp_path):
    root = tmp_path / "archive"
    (root / "_inbox").mkdir(parents=True)
    (root / "_inbox" / "1.txt").write_text(HEAD + BODY, encoding="utf-8")
    (root / "_inbox" / "2.txt").write_text("모르는방 님과 카카오톡 대화\n\n" + BODY, encoding="utf-8")
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"rooms": [
        {"hashedChatId": "id1", "title": "철수", "chatType": "DirectChat", "files": ["a.pdf"]},
    ]}), encoding="utf-8")

    report = process_inbox(root, snap, Policy())
    assert [s[:3] for s in report.saved] == [("id1", "철수", 4)]
    assert [t for t, _ in report.local] == ["모르는방"] and not report.skipped
    local_dirs = [d for d in root.glob("pc-*") if d.is_dir()]
    assert len(local_dirs) == 1 and (local_dirs[0] / "messages" / "2024-01.txt").exists()
    assert json.loads((local_dirs[0] / "manifest.json").read_text(encoding="utf-8"))["chatType"] is None
    assert (root / "id1_철수" / "messages" / "2024-01.txt").exists()
    manifest = json.loads((root / "id1_철수" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["messageCount"] == 4 and manifest["firstDate"] == "2024-01-02"
    assert not any((root / "_inbox").glob("*.txt"))
    index = (root / "index.md").read_text(encoding="utf-8").splitlines()
    assert sum(1 for line in index if line.startswith("| 2024-")) == 2
    assert any("철수" in line and "id1_철수" in line for line in index)

    # 같은 내용 재처리는 새 메시지 0건, 제목이 바뀌면 폴더 이름을 맞춘다
    snap.write_text(json.dumps({"rooms": [
        {"hashedChatId": "id1", "title": "철수2", "chatType": "DirectChat", "files": ["a.pdf"]},
    ]}, ensure_ascii=False), encoding="utf-8")
    (root / "_inbox" / "3.txt").write_text(HEAD.replace("철수", "철수2") + BODY, encoding="utf-8")
    report = process_inbox(root, snap, Policy())
    assert report.saved[0][2] == 0
    assert (root / "id1_철수2" / "manifest.json").exists() and not (root / "id1_철수").exists()
    assert report.renamed_rooms == [("철수", "철수2")]


def test_policy_exclude_and_allow(tmp_path):
    assert not Policy(exclude={"x"}).includes("x") and Policy(exclude={"x"}).includes("y")
    assert Policy("allow", allow={"x"}).includes("x") and not Policy("allow").includes("y")


def test_pipeline_merges_same_room_exported_twice(tmp_path):
    root = tmp_path / "archive"
    (root / "_inbox").mkdir(parents=True)
    (root / "_inbox" / "1.txt").write_text(HEAD + BODY, encoding="utf-8")
    (root / "_inbox" / "2.txt").write_text(HEAD + BODY + "[철수] [오후 3:00] 늦게 온 메시지\n", encoding="utf-8")
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"rooms": [
        {"hashedChatId": "id1", "title": "철수", "chatType": "DirectChat", "files": []},
    ]}, ensure_ascii=False), encoding="utf-8")
    report = process_inbox(root, snap, Policy())
    assert [s[:3] for s in report.saved] == [("id1", "철수", 5)] and not report.local and not report.skipped
    assert report.saved[0][3] == "unique-title"


def test_cloud_response_parsing():
    from kakaotalk_archive.cloud import parse_file_names, parse_rooms

    rooms = parse_rooms([{"data": {"list": [{"hashedChatId": "a", "title": "방", "chatType": "MultiChat", "count": 3}]}}])
    assert rooms == {"a": {"title": "방", "chatType": "MultiChat", "count": 3}}
    names = parse_file_names([{"x": [{"originalFileName": "a.pdf"}, {"originalFileName": "b.pdf"}, {"id": 1}]}, {"y": {"originalFileName": "a.pdf"}}])
    assert names == {"a.pdf", "b.pdf"}


def test_local_room_is_adopted_when_cloud_match_appears(tmp_path):
    root = tmp_path / "archive"
    inbox = root / "_inbox"
    inbox.mkdir(parents=True)
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"rooms": []}), encoding="utf-8")
    (inbox / "1.txt").write_text(HEAD + BODY, encoding="utf-8")
    process_inbox(root, empty, Policy())
    assert len(list(root.glob("pc-*"))) == 1

    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"rooms": [
        {"hashedChatId": "id1", "title": "철수", "chatType": "DirectChat", "files": ["a.pdf"]},
    ]}, ensure_ascii=False), encoding="utf-8")
    (inbox / "1.txt").write_text(HEAD + BODY + "[철수] [오후 3:00] 새 메시지\n", encoding="utf-8")
    report = process_inbox(root, snap, Policy())
    assert report.saved[0][2] == 1  # 옮겨 온 4건은 새 메시지가 아니다
    assert not list(root.glob("pc-*")) and (root / "id1_철수").is_dir()
    assert json.loads((root / "id1_철수" / "manifest.json").read_text(encoding="utf-8"))["messageCount"] == 5


def test_empty_export_is_skipped_not_saved(tmp_path):
    root = tmp_path / "archive"
    (root / "_inbox").mkdir(parents=True)
    (root / "_inbox" / "1.txt").write_text("빈방 님과 카카오톡 대화\n저장한 날짜 : 2024-03-01 10:00:00\n", encoding="utf-8")
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"rooms": []}), encoding="utf-8")
    report = process_inbox(root, snap, Policy())
    assert report.empty == ["빈방"] and not report.local and not report.skipped
    assert not list(root.glob("pc-*")) and not list((root / "_inbox").glob("*.txt"))


def test_room_with_only_join_leave_lines_is_not_saved(tmp_path):
    root = tmp_path / "archive"
    (root / "_inbox").mkdir(parents=True)
    head = "스태프방 님과 카카오톡 대화\n저장한 날짜 : 2024-03-01 10:00:00\n\n"
    body = "--------------- 2019년 12월 13일 금요일 ---------------\n김성결님이 나갔습니다.\n"
    (root / "_inbox" / "1.txt").write_text(head + body, encoding="utf-8")
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"rooms": []}), encoding="utf-8")
    report = process_inbox(root, snap, Policy())
    assert report.empty == ["스태프방"] and not list(root.glob("pc-*"))


def _snapshot(tmp_path, *rooms):
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"rooms": [
        {"hashedChatId": i, "title": t, "chatType": "DirectChat", "files": []} for i, t in rooms
    ]}, ensure_ascii=False), encoding="utf-8")
    return snap


OTHER = f"""--------------- 2025년 5월 6일 화요일 ---------------
[영희] [오전 7:00] 다른 방의 첫 메시지
[나] [오전 7:01] 답장
"""


def test_same_title_room_seen_in_a_later_run_does_not_duplicate_earlier_match(tmp_path):
    root = tmp_path / "archive"
    inbox = root / "_inbox"
    inbox.mkdir(parents=True)
    snap = _snapshot(tmp_path, ("c1", "철수"))

    (inbox / "1.txt").write_text(HEAD + BODY, encoding="utf-8")  # 1차 순회: 이 이름의 방은 하나만 보인다
    assert process_inbox(root, snap, Policy()).saved[0][3] == "unique-title"

    (inbox / "1.txt").write_text(HEAD + BODY, encoding="utf-8")  # 2차 순회: 같은 이름의 다른 방이 나타난다
    (inbox / "2.txt").write_text(HEAD + OTHER, encoding="utf-8")
    report = process_inbox(root, snap, Policy())

    assert [s[:3] for s in report.saved] == [("c1", "철수", 0)]  # 처음 정한 방을 그대로 쓰고 중복 폴더를 만들지 않는다
    assert [d.name for d in root.glob("pc-*")] != [] and len(list(root.glob("pc-*"))) == 1  # 새 방만 PC ID로 저장
    assert [t for t, _ in report.uncertain] == ["철수"] and report.uncertain[0][1].startswith("pc-")
    assert json.loads((root / "c1_철수" / "manifest.json").read_text(encoding="utf-8"))["messageCount"] == 4


def test_legacy_duplicate_local_folder_is_merged_into_cloud_folder(tmp_path):
    import shutil

    root = tmp_path / "archive"
    (root / "_inbox").mkdir(parents=True)
    snap = _snapshot(tmp_path, ("c1", "철수"))
    (root / "_inbox" / "1.txt").write_text(HEAD + BODY, encoding="utf-8")
    process_inbox(root, snap, Policy())

    local_id = parse_export(HEAD + BODY).local_id
    dup = root / f"{local_id}_철수"
    shutil.copytree(root / "c1_철수", dup)  # 이전 버전이 남긴 같은 방의 PC ID 복사본
    manifest = json.loads((dup / "manifest.json").read_text(encoding="utf-8"))
    manifest.update(id=local_id, matchEvidence="none")
    (dup / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (root / "state.json").unlink()  # 상태 파일이 없는 이전 형식

    report = process_inbox(root, snap, Policy())
    assert report.merged_local == 1 and not dup.exists()
    assert json.loads((root / "c1_철수" / "manifest.json").read_text(encoding="utf-8"))["messageCount"] == 4


def test_user_match_override_wins_and_none_keeps_room_local(tmp_path):
    root = tmp_path / "archive"
    inbox = root / "_inbox"
    inbox.mkdir(parents=True)
    local_id = parse_export(HEAD + BODY).local_id
    snap = _snapshot(tmp_path, ("c1", "철수"), ("c2", "다른 이름"))

    (inbox / "1.txt").write_text(HEAD + BODY, encoding="utf-8")
    report = process_inbox(root, snap, Policy(match={local_id: "c2"}))  # 이름이 달라도 사용자가 정한 방으로 간다
    assert report.saved[0][0] == "c2" and report.saved[0][3] == "config"
    assert (root / "c2_다른 이름").is_dir()

    root2 = tmp_path / "archive2"
    (root2 / "_inbox").mkdir(parents=True)
    (root2 / "_inbox" / "1.txt").write_text(HEAD + BODY, encoding="utf-8")
    report = process_inbox(root2, snap, Policy(match={local_id: "none"}))  # 클라우드와 이름이 같아도 PC 전용으로 고정
    assert report.local and not report.saved and len(list(root2.glob("pc-*"))) == 1


def test_load_policy_reads_match_table(tmp_path):
    from kakaotalk_archive.pipeline import load_policy

    cfg = tmp_path / "config.toml"
    cfg.write_text('[backup]\nmode = "all"\n\n[match]\n"pc-abc" = "c1"\n"pc-def" = "none"\n', encoding="utf-8")
    assert load_policy(cfg).match == {"pc-abc": "c1", "pc-def": "none"}


JOIN = "--------------- 2024년 1월 2일 화요일 ---------------\n영희님이 들어왔습니다.\n"


def test_local_id_ignores_join_lines_at_day_start():
    a = parse_export(HEAD + JOIN + "[철수] [오전 9:05] 하나\n")
    b = parse_export(HEAD + JOIN + "[민수] [오전 9:07] 둘\n")
    assert a.local_id != b.local_id  # 입장 줄이 같아도 첫 메시지가 다르면 다른 방
    assert a.local_id != a.legacy_local_id


def test_legacy_pc_folder_moves_to_new_id(tmp_path):
    root = tmp_path / "archive"
    inbox = root / "_inbox"
    inbox.mkdir(parents=True)
    snap = tmp_path / "empty.json"
    snap.write_text(json.dumps({"rooms": []}), encoding="utf-8")
    text = HEAD + JOIN + "[철수] [오전 9:05] 하나\n"
    ex = parse_export(text)
    old = root / f"{ex.legacy_local_id}_철수"
    (old / "messages").mkdir(parents=True)
    (old / "messages" / "2024-01.txt").write_text(JOIN + "[철수] [오전 9:05] 하나\n", encoding="utf-8")
    (old / "manifest.json").write_text(json.dumps({"id": ex.legacy_local_id, "title": "철수"}), encoding="utf-8")
    (root / "state.json").write_text(json.dumps({"pc": {ex.legacy_local_id: {"title": "철수", "cloud": None, "evidence": "none"}}}), encoding="utf-8")
    (inbox / "1.txt").write_text(text, encoding="utf-8")
    report = process_inbox(root, snap, Policy())
    assert [d.name for d in root.glob("pc-*")] == [f"{ex.local_id}_철수"]
    assert json.loads((root / "state.json").read_text(encoding="utf-8"))["pc"].keys() == {ex.local_id}
    assert report.local and not report.skipped
