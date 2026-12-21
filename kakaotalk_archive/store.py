"""방별 폴더에 메시지를 증분 저장한다."""
from __future__ import annotations

import shutil
from pathlib import Path

from .clock import now_iso
from .jsonio import read_json, write_json, write_text
from .matcher import CloudRoom
from .naming import folder_name
from .parser import Export, merge, parse_export, render_months


def room_dir(root: Path, room: CloudRoom) -> Path:
    """ID 접두사로 기존 폴더를 찾아 제목이 바뀌었으면 이름을 맞춘다."""
    want = root / folder_name(room.id, room.title)
    for old in root.glob(f"{room.id}_*"):
        if old.is_dir() and old != want:
            old.rename(want)
    return want


ATTACHMENTS_FILE = "attachments.json"  # 방 폴더의 받은 첨부 기록: {"files": {항목 ID: 기록}, "media": {...}}


def load_index(directory: Path) -> dict:
    index = read_json(directory / ATTACHMENTS_FILE)
    return {"files": index.get("files", {}), "media": index.get("media", {})}


def save_index(directory: Path, index: dict) -> None:
    write_json(directory / ATTACHMENTS_FILE, index, indent=1)


def load_existing(directory: Path) -> Export:
    months = sorted((directory / "messages").glob("*.txt"))
    return parse_export("".join(p.read_text(encoding="utf-8") for p in months))


def save_room(root: Path, room: CloudRoom, new: Export, evidence: str, reason: str = "", local_id: str | None = None) -> int:
    """병합 결과를 쓰고 이번에 늘어난 메시지 수를 돌려준다.

    클라우드에 매칭된 방(local_id 지정)에 이전 실행이 PC ID(pc-…)로 저장해 둔 폴더가 있으면 합친 뒤 옮긴다."""
    directory = room_dir(root, room)
    old = load_existing(directory)
    adopted = [d for d in root.glob(f"{local_id}_*") if d.is_dir()] if local_id and local_id != room.id else []
    adopted_counts = []
    for src in adopted:
        part = load_existing(src)
        adopted_counts.append(part.message_count)
        old = merge(old, part)
    merged = merge(old, new)
    for month, text in render_months(merged).items():
        target = directory / "messages" / f"{month}.txt"
        if not target.exists() or target.read_text(encoding="utf-8") != text:
            write_text(target, text)
    span = merged.date_range
    write_json(directory / "manifest.json", {
        "id": room.id,
        "title": room.title,
        "chatType": room.chat_type or None,  # 클라우드에 없는 방은 종류를 모른다
        "matchEvidence": evidence,
        "unmatchedReason": reason or None,
        "messageCount": merged.message_count,
        "firstDate": span[0] if span else None,
        "lastDate": span[1] if span else None,
        "people": sorted({m.sender for d in merged.days.values() for m in d.messages if m.sender}),
        "lastBackupAt": now_iso(),
    })
    if adopted:  # 합친 내용이 모두 들어간 것을 디스크에서 다시 읽어 확인한 뒤에만 지운다
        on_disk = load_existing(directory).message_count
        for src, count in zip(adopted, adopted_counts):
            if on_disk >= count:
                shutil.rmtree(src)
    return merged.message_count - old.message_count
