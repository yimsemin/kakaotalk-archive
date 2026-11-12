"""방별 폴더에 메시지를 증분 저장한다."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .matcher import CloudRoom
from .naming import folder_name
from .parser import Export, merge, parse_export, render_months


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def room_dir(root: Path, room: CloudRoom) -> Path:
    """ID 접두사로 기존 폴더를 찾아 제목이 바뀌었으면 이름을 맞춘다."""
    want = root / folder_name(room.id, room.title)
    for old in root.glob(f"{room.id}_*"):
        if old.is_dir() and old != want:
            old.rename(want)
    return want


def load_existing(directory: Path) -> Export:
    months = sorted((directory / "messages").glob("*.txt"))
    return parse_export("".join(p.read_text(encoding="utf-8") for p in months))


def save_room(root: Path, room: CloudRoom, new: Export, evidence: str) -> int:
    """병합 결과를 쓰고 이번에 늘어난 메시지 수를 돌려준다."""
    directory = room_dir(root, room)
    old = load_existing(directory)
    merged = merge(old, new)
    for month, text in render_months(merged).items():
        target = directory / "messages" / f"{month}.txt"
        if not target.exists() or target.read_text(encoding="utf-8") != text:
            _write(target, text)
    added = merged.message_count - old.message_count
    span = merged.date_range
    manifest = {
        "id": room.id,
        "title": room.title,
        "chatType": room.chat_type,
        "matchEvidence": evidence,
        "messageCount": merged.message_count,
        "firstDate": span[0] if span else None,
        "lastDate": span[1] if span else None,
        "lastBackupAt": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    _write(directory / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return added
