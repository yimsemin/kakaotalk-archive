"""legacy.py(이전 버전 archive 정리)를 시험한다. legacy.py를 지우면 이 파일도 지운다."""
import json
import shutil

from kakaotalk_archive.config import Policy
from kakaotalk_archive.parser import parse_export
from kakaotalk_archive.pipeline import process_inbox
from tests.samples import BODY, HEAD, JOIN, make_inbox, read_json, write_snapshot


def test_duplicate_local_folder_without_state_file_is_merged_into_cloud_folder(tmp_path):
    root = make_inbox(tmp_path, **{"1": HEAD + BODY})
    snap = write_snapshot(tmp_path, ("c1", "철수"))
    process_inbox(root, snap, Policy())

    local_id = parse_export(HEAD + BODY).local_id
    dup = root / f"{local_id}_철수"
    shutil.copytree(root / "c1_철수", dup)  # 이전 버전이 남긴 같은 방의 PC ID 복사본
    manifest = read_json(dup / "manifest.json")
    manifest.update(id=local_id, matchEvidence="none")
    (dup / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (root / "state.json").unlink()  # 상태 파일이 없는 이전 형식

    report = process_inbox(root, snap, Policy())
    assert report.merged_local == 1 and not dup.exists()
    assert read_json(root / "c1_철수" / "manifest.json")["messageCount"] == 4


def test_pc_folder_with_old_id_formula_moves_to_new_id(tmp_path):
    text = HEAD + JOIN + "[철수] [오전 9:05] 하나\n"
    ex = parse_export(text)
    old_id = ex.id_with_system_lines
    assert old_id != ex.local_id
    root = make_inbox(tmp_path, **{"1": text})
    old = root / f"{old_id}_철수"
    (old / "messages").mkdir(parents=True)
    (old / "messages" / "2024-01.txt").write_text(JOIN + "[철수] [오전 9:05] 하나\n", encoding="utf-8")
    (old / "manifest.json").write_text(json.dumps({"id": old_id, "title": "철수"}), encoding="utf-8")
    (root / "state.json").write_text(json.dumps({"pc": {old_id: {"title": "철수", "cloud": None, "evidence": "none"}}}), encoding="utf-8")

    report = process_inbox(root, write_snapshot(tmp_path), Policy())
    assert [d.name for d in root.glob("pc-*")] == [f"{ex.local_id}_철수"]
    assert read_json(root / "state.json")["pc"].keys() == {ex.local_id}
    assert report.local and not report.skipped
