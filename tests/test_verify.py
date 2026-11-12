import hashlib
import json
from datetime import datetime

from kakaotalk_archive.naming import attachment_name
from kakaotalk_archive.verify import OK, SUSPECT, UNDECIDABLE, verify_room

TEXT = """\
--------------- 2026년 3월 5일 목요일 ---------------
[나] [오후 2:03] 파일: 계획서.pdf
[나] [오후 2:05] 사진 2장
[나] [오후 2:10] 안녕
"""


def ms(hour, minute):
    return int(datetime(2026, 3, 5, hour, minute, 30).timestamp() * 1000)


def make_room(tmp_path, room_id="a" * 32, text=TEXT, files=(), media=(), count=3):
    d = tmp_path / f"{room_id}_방"
    (d / "messages").mkdir(parents=True)
    (d / "messages" / "2026-03.txt").write_text(text, encoding="utf-8")
    (d / "manifest.json").write_text(json.dumps({"id": room_id, "title": "방", "messageCount": count}), encoding="utf-8")
    index = {"files": {}, "media": {}}
    for kind, items in (("files", files), ("media", media)):
        (d / kind).mkdir()
        for n, (created, original, data) in enumerate(items):
            name = attachment_name(created, f"{n:024x}", original, "jpg")
            (d / kind / name).write_bytes(data)
            index[kind][f"{n:024x}"] = {"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "createdAt": str(created)}
    if files or media:
        (d / "attachments.json").write_text(json.dumps(index), encoding="utf-8")
    return d, index


def test_complete_backup_is_ok(tmp_path):
    d, _ = make_room(tmp_path, files=[(ms(14, 3), "계획서.pdf", b"x")], media=[(ms(14, 5), None, b"1"), (ms(14, 5), None, b"2")])
    assert verify_room(d, rehash=True).status == OK


def test_missing_file_and_photo_are_suspect(tmp_path):
    d, _ = make_room(tmp_path, files=[(ms(9, 0), "다른.pdf", b"x")], media=[(ms(14, 5), None, b"1")])
    r = verify_room(d)
    assert r.status == SUSPECT
    text = "\n".join(r.suspects)
    assert "계획서.pdf" in text and "사진·동영상 1개" in text  # 내보내기에만 있는 파일, 사진 2장 중 1장 없음


def test_photo_time_tolerates_one_minute(tmp_path):
    d, _ = make_room(tmp_path, files=[(ms(14, 3), "계획서.pdf", b"x")], media=[(ms(14, 4), None, b"1"), (ms(14, 6), None, b"2")])
    assert verify_room(d).status == OK


def test_changed_file_detected_by_size_and_hash(tmp_path):
    d, index = make_room(tmp_path, files=[(ms(14, 3), "계획서.pdf", b"abc")], media=[(ms(14, 5), None, b"1"), (ms(14, 5), None, b"2")])
    path = d / "files" / next(iter(index["files"].values()))["name"]
    path.write_bytes(b"abd")  # 같은 크기, 다른 내용
    assert verify_room(d).status == OK  # 해시는 --hash일 때만
    assert verify_room(d, rehash=True).status == SUSPECT
    path.write_bytes(b"abcd")
    assert "크기가 기록과 다름" in "\n".join(verify_room(d).suspects)


def test_server_size_difference_is_reported(tmp_path):
    d, index = make_room(tmp_path, files=[(ms(14, 3), "계획서.pdf", b"x")], media=[(ms(14, 5), None, b"1"), (ms(14, 5), None, b"2")])
    index["media"]["000000000000000000000000"]["expectedSize"] = 999
    (d / "attachments.json").write_text(json.dumps(index), encoding="utf-8")
    assert "목록과 다른 크기" in "\n".join(verify_room(d).suspects)


def test_message_count_mismatch_is_suspect(tmp_path):
    d, _ = make_room(tmp_path, text=TEXT.split("\n", 2)[0] + "\n[나] [오후 2:10] 안녕\n", count=3)
    assert verify_room(d).status == SUSPECT


def test_pc_only_room_with_attachments_is_undecidable(tmp_path):
    d, _ = make_room(tmp_path, room_id="pc-" + "b" * 16)
    assert verify_room(d).status == UNDECIDABLE


def test_cloud_only_outside_export_span_is_note_only(tmp_path):
    old = int(datetime(2020, 1, 1, 9, 0).timestamp() * 1000)
    d, _ = make_room(tmp_path, files=[(ms(14, 3), "계획서.pdf", b"x"), (old, "옛날.pdf", b"y")],
                     media=[(ms(14, 5), None, b"1"), (ms(14, 5), None, b"2")])
    r = verify_room(d)
    assert r.status == OK and any("기간" in n for n in r.notes)
