"""PC 방(내보내기)을 톡클라우드 방(ID)에 매칭한다. 확인할 수 없으면 추측하지 않고 매칭하지 않는다(호출자가 PC ID로 저장한다)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

BACKUP_TYPES = {"MemoChat", "DirectChat", "MultiChat"}  # 나와의 대화, 1:1, 그룹


@dataclass(frozen=True)
class CloudRoom:
    id: str  # hashedChatId
    title: str
    chat_type: str
    files: frozenset[str]  # 톡클라우드 originalFileName 집합


@dataclass(frozen=True)
class Match:
    room: CloudRoom | None
    evidence: str | None  # "files"(첨부 파일명 겹침) | "unique-title"(양쪽에서 이름이 유일)
    reason: str  # 매칭하지 못한 사유(매칭되면 빈 문자열)


def load_snapshot(path: Path) -> list[CloudRoom]:
    """톡클라우드 스냅샷 JSON: {"rooms": [{"hashedChatId", "title", "chatType", "files": [이름...]}]}"""
    data = json.loads(path.read_text(encoding="utf-8"))
    return [
        CloudRoom(r["hashedChatId"], r["title"], r["chatType"], frozenset(r.get("files", [])))
        for r in data["rooms"]
    ]


def _no(reason: str) -> Match:
    return Match(None, None, reason)


def match_room(title: str, export_files: set[str], cloud: list[CloudRoom], pc_title_count: int) -> Match:
    """title: 내보내기 첫 줄 이름, export_files: 내보내기의 첨부 파일명, pc_title_count: 이번 PC 순회에서 같은 이름의 방 수."""
    cands = [r for r in cloud if r.title == title]
    if not cands:
        return _no("클라우드에 같은 이름의 방이 없음")
    scores = {r.id: len(export_files & r.files) for r in cands}
    ranked = sorted(cands, key=lambda r: scores[r.id], reverse=True)
    best = ranked[0]
    if scores[best.id] > 0:
        if len(ranked) == 1 or scores[ranked[1].id] < scores[best.id]:
            return Match(best, "files", "")
        return _no("이름이 같은 방들과 첨부 파일명 겹침이 같아 구분되지 않음")
    if len(cands) == 1 and pc_title_count == 1:
        only = cands[0]
        if export_files and only.files:
            return _no("첨부 파일명이 전혀 겹치지 않음")
        return Match(only, "unique-title", "")
    return _no("이름이 같은 방이 여럿이고 구분할 첨부 파일명이 없음")
