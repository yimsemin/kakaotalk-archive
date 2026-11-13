import json

from kakaotalk_archive.index import build_index


def room(root, name, last, count, attachments=None, title="방"):
    d = root / name
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps({"id": name, "title": title, "chatType": "MultiChat", "messageCount": count,
                                                  "firstDate": "2020-01-01", "lastDate": last}), encoding="utf-8")
    if attachments:
        (d / "attachments.json").write_text(json.dumps(attachments), encoding="utf-8")


def test_index_lists_rooms_newest_first_with_counts(tmp_path):
    room(tmp_path, "old_a", "2021-01-01", 3)
    room(tmp_path, "new_b", "2025-05-05", 7, {"files": {"1": {}, "2": {}}, "media": {"3": {}}})
    assert build_index(tmp_path) == 2
    rows = [line for line in (tmp_path / "index.md").read_text(encoding="utf-8").splitlines() if line.startswith("| 20")]
    assert [r.split("|")[1].strip() for r in rows] == ["2025-05-05", "2021-01-01"]
    assert rows[0].split("|")[3].strip() == "7" and rows[0].split("|")[4].strip() == "3"  # 메시지 7, 첨부 3
    assert rows[1].split("|")[4].strip() == "0"
