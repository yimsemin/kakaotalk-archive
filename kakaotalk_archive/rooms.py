"""백업 대상 고르기: 아는 방 목록(백업 폴더·톡클라우드 스냅샷), 대화한 사람, 방 선택의 변경과 화면에 보일 내용.

어느 방을 백업할지는 설정 `[backup]`(config.Policy)이 정하고, 이 모듈은 그 판단에 필요한 방 정보를 모은다.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .config import Policy
from .jsonio import read_json, write_json
from .matcher import BACKUP_TYPES, load_snapshot
from .parser import Export
from .store import load_existing


@dataclass
class Room:
    id: str
    title: str = ""
    chat_type: str = ""  # 클라우드에 없는 방은 비어 있다
    people: set[str] = field(default_factory=set)  # 이 방에 메시지를 보낸 사람(1:1은 상대 이름 포함)
    last_date: str = ""
    saved: bool = False  # 백업 폴더에 이 방의 폴더가 있는가
    aliases: set[str] = field(default_factory=set)  # 같은 방의 PC ID
    found: set[str] = field(default_factory=set)  # 카카오톡 검색에 이 방이 나온 이름(말한 적이 없어도 참여자일 수 있다)


def senders(export: Export) -> list[str]:
    return sorted({m.sender for d in export.days.values() for m in d.messages if m.sender})


def participants(people, title: str, chat_type: str) -> set[str]:
    """사람 규칙과 대조할 이름. 1:1 방은 상대가 말한 적이 없어도 방 이름이 상대 이름이다."""
    return set(people) | ({title} if chat_type == "DirectChat" and title else set())


def catalog(root: Path, snapshot: Path | None = None) -> dict[str, Room]:
    """아는 방 전부: 저장한 방, 내보낸 적은 있지만 저장하지 않은 방(state.json의 seen), 톡클라우드 스냅샷의 방."""
    rooms: dict[str, Room] = {}

    def add(room_id: str, title: str, chat_type: str, people=(), last_date: str = "") -> Room:
        room = rooms.setdefault(room_id, Room(room_id))
        room.title = room.title or title
        room.chat_type = room.chat_type or chat_type
        room.people |= participants(people, title, chat_type)
        room.last_date = max(room.last_date, last_date)
        return room

    snapshot = snapshot or root / "cloud_snapshot.json"
    if snapshot.exists():
        for r in load_snapshot(snapshot):  # 지금 이름이 우선이라 먼저 넣는다
            if r.chat_type in BACKUP_TYPES:
                add(r.id, r.title, r.chat_type)
    for manifest in root.glob("*/manifest.json"):
        info = read_json(manifest)
        if not info.get("id"):
            continue
        people = info.get("people")
        if people is None:  # 사람 목록을 적기 전에 저장한 방은 대화에서 읽는다
            people = senders(load_existing(manifest.parent))
        add(info["id"], info.get("title") or "", info.get("chatType") or "", people, info.get("lastDate") or "").saved = True
    state = read_json(root / "state.json")
    local_ids: dict[str, set[str]] = {}  # 클라우드 방 ID → PC ID
    for room_id, entry in state.get("seen", {}).items():
        add(room_id, entry.get("title", ""), entry.get("chatType", ""), entry.get("people", ()), entry.get("lastDate", ""))
        if entry.get("localId"):
            local_ids.setdefault(room_id, set()).add(entry["localId"])
    for room_id, names in state.get("found", {}).items():
        room = add(room_id, "", "")
        room.people |= set(names)
        room.found |= set(names)
    for local_id, entry in state.get("pc", {}).items():
        if entry.get("cloud"):
            local_ids.setdefault(entry["cloud"], set()).add(local_id)
    for room_id, ids in local_ids.items():
        if room_id in rooms:
            rooms[room_id].aliases |= ids - {room_id}
            for local_id in ids - {room_id}:
                if (old := rooms.pop(local_id, None)) is not None:
                    rooms[room_id].people |= old.people
                    rooms[room_id].found |= old.found
    return rooms


# --- 검색 확인 표시: _inbox의 내보내기 중 어느 것이 누구의 검색에서 나왔는가 ------------------------------

SEARCH_MARKS = "search.json"  # {"verified": 검색 확인을 마쳤는가, "found": {파일 이름: [이름]}, "error": 못 마친 이유, "skippedUnread": 수}


def read_marks(inbox: Path) -> dict:
    return read_json(inbox / SEARCH_MARKS)


def write_marks(inbox: Path, marks: dict) -> None:
    inbox.mkdir(parents=True, exist_ok=True)
    write_json(inbox / SEARCH_MARKS, marks)


def included(policy: Policy, room: Room) -> bool:
    return policy.includes(room.id, room.people, room.aliases)


def choose(policy: Policy, rooms: list[Room], include: bool) -> None:
    """방을 켜거나 끈다. 기본 방식과 사람 규칙만으로 같은 결과가 나오면 방 ID를 적어 두지 않는다."""
    for room in rooms:
        ids = {room.id, *room.aliases}
        if include:
            policy.exclude -= ids
            if not included(policy, room):
                policy.allow.add(room.id)
        else:
            policy.allow -= ids
            if included(policy, room):
                policy.exclude.add(room.id)


def view(policy: Policy, rooms: dict[str, Room]) -> dict:
    """화면에 보낼 내용. 설정에만 있고 정보가 없는 방 ID도 다시 켤 수 있게 함께 보인다."""
    listed = dict(rooms)
    aliases = {a for r in rooms.values() for a in r.aliases}
    for room_id in (policy.exclude | policy.allow) - listed.keys() - aliases:
        listed[room_id] = Room(room_id)
    ordered = sorted(listed.values(), key=lambda r: (r.title, r.id))
    ordered.sort(key=lambda r: r.last_date, reverse=True)
    known = Counter(name for r in rooms.values() for name in r.people)

    def matched(room: Room) -> list[str]:
        """직접 고르지 않았는데 사람 조건으로 켜진 방은 그 조건을 알린다."""
        if policy.mode != "allow" or {room.id, *room.aliases} & policy.exclude:
            return []
        return [" + ".join(rule) for rule in policy.matched(room.people)]

    return {
        "mode": policy.mode,
        "rules": [{"names": list(rule), "rooms": sum(set(rule) <= r.people for r in rooms.values())} for rule in policy.rules],
        "knownPeople": sorted(known),
        "rooms": [{"id": r.id, "title": r.title, "chatType": r.chat_type, "lastDate": r.last_date, "saved": r.saved,
                   "people": sorted(r.people), "included": included(policy, r), "picked": bool({r.id, *r.aliases} & policy.allow),
                   "removed": bool({r.id, *r.aliases} & policy.exclude), "byRules": matched(r), "bySearch": sorted(r.found)}
                  for r in ordered],
    }
