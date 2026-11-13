from kakaotalk_archive.matcher import CloudRoom
from kakaotalk_archive.parser import parse_export
from kakaotalk_archive.store import load_existing, save_room
from tests.samples import BODY, HEAD, read_json

ROOM = CloudRoom("id1", "철수", "DirectChat", frozenset())


def test_save_is_incremental_and_writes_manifest(tmp_path):
    ex = parse_export(HEAD + BODY)
    assert save_room(tmp_path, ROOM, ex, "files") == 4
    assert save_room(tmp_path, ROOM, ex, "files") == 0  # 같은 내용을 또 저장해도 늘지 않는다

    later = parse_export(HEAD + BODY + "[철수] [오후 3:00] 새 메시지\n")
    assert save_room(tmp_path, ROOM, later, "files") == 1
    directory = tmp_path / "id1_철수"
    assert load_existing(directory).message_count == 5
    manifest = read_json(directory / "manifest.json")
    assert manifest["messageCount"] == 5 and manifest["chatType"] == "DirectChat" and manifest["matchEvidence"] == "files"
    assert (manifest["firstDate"], manifest["lastDate"]) == ("2024-01-02", "2024-02-03")
    assert sorted(p.name for p in (directory / "messages").glob("*")) == ["2024-01.txt", "2024-02.txt"]
    assert not list(directory.rglob("*.tmp"))


def _local_folder(tmp_path):
    local = CloudRoom("pc-abc", "철수", "", frozenset())
    save_room(tmp_path, local, parse_export(HEAD + BODY), "none")
    return tmp_path / "pc-abc_철수"


def test_adopted_pc_folder_is_removed_once_its_messages_are_in_the_cloud_folder(tmp_path):
    local_dir = _local_folder(tmp_path)
    save_room(tmp_path, ROOM, parse_export(HEAD), "files", local_id="pc-abc")
    assert not local_dir.exists() and load_existing(tmp_path / "id1_철수").message_count == 4


def test_adopted_pc_folder_is_kept_when_merged_messages_did_not_reach_the_disk(tmp_path, monkeypatch):
    from kakaotalk_archive import store

    local_dir = _local_folder(tmp_path)
    real = store.write_text
    monkeypatch.setattr(store, "write_text", lambda path, text: None if path.parent.name == "messages" else real(path, text))
    save_room(tmp_path, ROOM, parse_export(HEAD), "files", local_id="pc-abc")
    assert local_dir.exists()  # 확인하지 못한 내용은 지우지 않는다
