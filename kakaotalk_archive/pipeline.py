"""받은 내보내기(_inbox)를 매칭해 방별 폴더에 저장하고 보고서를 만든다."""
from __future__ import annotations

from pathlib import Path

from . import legacy
from .config import Policy
from .index import build_index
from .jsonio import read_json, write_json, write_text
from .matcher import BACKUP_TYPES, CloudRoom, Match, load_snapshot, match_room
from .naming import PC_PREFIX
from .parser import Export, parse_export
from .report import Report
from .rooms import SEARCH_MARKS, Room, catalog, participants, read_marks, senders, write_marks
from .store import load_existing, save_room

Exports = list[tuple[Path, Export]]
UNVERIFIED = "_unverified"  # 검색 확인을 못 마쳐 지우지 않고 남긴, 대상이 아닌 방의 내보내기


def _same_room_key(ex: Export, path: Path) -> tuple:
    """같은 방의 내보내기는 이름과 가장 오래된 날의 메시지가 같다. 날짜가 없으면 파일마다 다른 방으로 본다."""
    if not ex.days:
        return (path.name,)
    first = next(iter(ex.days.values()))
    return (ex.title, tuple(m.key for m in first.messages))


def _read_inbox(inbox: Path, found: dict[str, set[str]]) -> Exports:
    """_inbox의 내보내기를 읽는다. 순회 중 순서가 바뀌어 같은 방을 두 번 내보낸 경우는 더 긴 쪽만 남기고 다른 파일은 지운다.
    found(파일 이름→검색에 나온 이름)는 남긴 파일로 옮긴다."""
    exports: Exports = []
    best: dict[tuple, int] = {}
    for path in sorted(inbox.glob("*.txt")):
        ex = parse_export(path.read_text(encoding="utf-8"))
        key = _same_room_key(ex, path)
        if key not in best:
            best[key] = len(exports)
            exports.append((path, ex))
        elif ex.message_count > exports[best[key]][1].message_count:
            old = exports[best[key]][0]
            found.setdefault(path.name, set()).update(found.get(old.name, ()))
            old.unlink()
            exports[best[key]] = (path, ex)
        else:
            found.setdefault(exports[best[key]][0].name, set()).update(found.get(path.name, ()))
            path.unlink()
    return exports


def _count_pc_titles(state: dict, exports: Exports) -> dict[str, set[str]]:
    """이름별 PC 방 ID 집합. 순회를 나눠서 해도 같은 이름의 방 수를 알 수 있게 이전 실행에서 본 방까지 센다."""
    titles: dict[str, set[str]] = {}
    for lid, entry in state["pc"].items():
        titles.setdefault(entry["title"], set()).add(lid)
    for _, ex in exports:
        if ex.local_id:
            titles.setdefault(ex.title or "", set()).add(ex.local_id)
    return titles


def _match_export(ex: Export, state: dict, policy: Policy, cloud: list[CloudRoom], cloud_by_id: dict[str, CloudRoom],
                  pc_titles: dict[str, set[str]]) -> Match:
    title = ex.title or ""
    if ex.local_id in policy.match:  # 사용자가 정한 대응이 가장 우선한다
        chosen = policy.match[ex.local_id]
        if chosen == "none":
            return Match(None, None, "사용자 설정으로 PC 전용")
        if chosen in cloud_by_id:
            return Match(cloud_by_id[chosen], "config", "")
        return Match(None, None, "설정의 클라우드 방 ID를 스냅샷에서 찾지 못함")
    known = state["pc"].get(ex.local_id) if ex.local_id else None
    if known and known["cloud"] in cloud_by_id:  # 이전 실행에서 정한 방은 이름이 같은 방이 새로 보여도 그대로 쓴다
        return Match(cloud_by_id[known["cloud"]], known["evidence"], "")
    if not title:
        return Match(None, None, "내보내기 첫 줄에서 방 이름을 읽지 못함")
    m = match_room(title, ex.attachment_names, cloud, len(pc_titles.get(title, ())) or 1)
    if m.room and m.room.chat_type not in BACKUP_TYPES:
        return Match(None, None, f"백업 대상이 아닌 방 종류({m.room.chat_type})")
    return m


def _separate_shared_cloud_rooms(exports: Exports, matches: dict[Path, Match]) -> None:
    """서로 다른 PC 방이 한 클라우드 방에 몰리면 섞이지 않게 모두 PC ID로 따로 저장하도록 바꾼다.
    PC ID와 이름이 모두 같으면 한 방을 두 번 내보낸 것(그 사이 첫날에 새 메시지가 옴)이라 그대로 합친다."""
    rooms = {path: (ex.local_id or path.name, ex.title) for path, ex in exports}
    claimed: dict[str, list[Path]] = {}
    for path, m in matches.items():
        if m.room:
            claimed.setdefault(m.room.id, []).append(path)
    for paths in claimed.values():
        if len({rooms[path] for path in paths}) > 1:
            for path in paths:
                matches[path] = Match(None, None, "여러 PC 방이 같은 클라우드 방에 매칭되어 PC ID로 따로 저장")


def _remember(state: dict, room: CloudRoom, people: set[str], ex: Export, local_id: str | None) -> None:
    """저장하지 않는 방도 대시보드에서 다시 고를 수 있게 이름·사람·마지막 날짜만 적어 둔다(대화 내용은 적지 않는다)."""
    seen = state.setdefault("seen", {})
    if local_id and local_id != room.id:
        seen.pop(local_id, None)
    span = ex.date_range
    seen[room.id] = {"title": room.title, "chatType": room.chat_type, "people": sorted(people),
                     "lastDate": span[1] if span else "", "localId": local_id}


def _save_exports(root: Path, exports: Exports, matches: dict[Path, Match], state: dict, policy: Policy, report: Report,
                  known: dict[str, Room], found: dict[str, set[str]], unverified: bool) -> None:
    local_claims: dict[str, str] = {}  # PC ID → 처음 쓴 방 제목(첫날 메시지가 같은 서로 다른 방 감지)
    for path, ex in exports:
        m = matches[path]
        title = ex.title or path.name
        local_id = ex.local_id
        if m.room is not None:
            room, evidence, reason = m.room, m.evidence or "", ""
        elif not ex.has_body:  # 클라우드 방과 맞지 않는 방이 입퇴장 기록뿐이면 백업할 내용이 없다
            report.empty.append(title)
            path.unlink()
            continue
        elif local_id is None:
            report.skipped.append((title, "대화가 비어 있어 방을 식별할 수 없음"))
            continue
        elif local_id in local_claims and local_claims[local_id] != title:
            report.skipped.append((title, f"첫날 메시지가 '{local_claims[local_id]}'와 같아 구분되지 않음"))
            continue
        else:
            local_claims[local_id] = title
            room, evidence, reason = CloudRoom(local_id, title, "", frozenset()), "none", m.reason
        spoke = participants(senders(ex), room.title, room.chat_type)
        searched = found.get(path.name, set())
        people = spoke | searched | (known[room.id].people if room.id in known else set())
        aliases = (local_id,) if local_id else ()
        _remember(state, room, spoke, ex, local_id)
        first_found = searched - set(state.get("found", {}).get(room.id, ()))
        if searched:
            state.setdefault("found", {})[room.id] = sorted(set(state.get("found", {}).get(room.id, ())) | searched)
        if not policy.includes(room.id, people, aliases):
            report.excluded.append((room.id, room.title))
            if unverified:
                (root / UNVERIFIED).mkdir(exist_ok=True)
                path.replace(root / UNVERIFIED / path.name)
            else:
                path.unlink()
            continue
        # 검색어는 표시 이름의 일부일 수 있다(‘영희’ ↔ ‘영희회사’). 그런 이름으로 말했으면 ‘말한 기록 없음’으로 알리지 않는다
        spoke_as = {name for name in searched if any(name in sender for sender in spoke)}
        if first_found and not policy.includes(room.id, spoke | spoke_as, aliases):  # 대화 기록만으로는 대상이 아니었다
            report.by_search.append((room.title, sorted(searched)))
        added = save_room(root, room, ex, evidence, reason, local_id)
        if local_id:
            state["pc"][local_id] = {"title": title, "cloud": room.id if m.room is not None else None, "evidence": evidence}
        if m.room is None:
            report.local.append((title, reason))
        else:
            report.saved.append((room.id, room.title, added, evidence))
        path.unlink()


def _fold_local_folders(root: Path, state: dict, cloud_by_id: dict[str, CloudRoom], policy: Policy, report: Report,
                        known: dict[str, Room]) -> None:
    """나중에 클라우드 방으로 정해진 PC ID 폴더는 클라우드 폴더에 합쳐 없앤다."""
    for directory in sorted(root.glob(f"{PC_PREFIX}*_*")):
        local_id = directory.name.split("_", 1)[0]
        entry = state["pc"].get(local_id)
        room = cloud_by_id.get(entry["cloud"]) if entry and entry["cloud"] else None
        people = known[room.id].people if room is not None and room.id in known else set()
        if directory.is_dir() and room is not None and policy.includes(room.id, people, (local_id,)):
            save_room(root, room, load_existing(directory), entry["evidence"], "", local_id)
            report.merged_local += 1


def _flag_uncertain(state: dict, pc_titles: dict[str, set[str]], report: Report) -> None:
    for lid, entry in state["pc"].items():
        if entry["cloud"] and entry["evidence"] == "unique-title" and len(pc_titles.get(entry["title"], ())) > 1:
            report.uncertain.append((entry["title"], lid))


def _track_rooms(state: dict, cloud: list[CloudRoom], report: Report) -> None:
    known = state.get("rooms", {})
    now = {r.id: r.title for r in cloud if r.chat_type in BACKUP_TYPES}
    if known:  # 첫 실행은 전부 새 방이므로 비교하지 않는다
        report.new_rooms = [t for i, t in now.items() if i not in known]
        report.removed_rooms = [t for i, t in known.items() if i not in now]
        report.renamed_rooms = [(known[i], t) for i, t in now.items() if i in known and known[i] != t]
    state["rooms"] = now


def process_inbox(root: Path, snapshot: Path, policy: Policy) -> Report:
    root.mkdir(parents=True, exist_ok=True)
    cloud = load_snapshot(snapshot)
    cloud_by_id = {r.id: r for r in cloud}
    report = Report()
    state = read_json(root / "state.json")
    if "pc" not in state:
        legacy.backfill_pc(root, state)

    inbox = root / "_inbox"
    marks = read_marks(inbox)
    found = {name: set(people) for name, people in marks.get("found", {}).items()}
    exports = _read_inbox(inbox, found)
    legacy.migrate_ids(root, state, exports)
    pc_titles = _count_pc_titles(state, exports)
    matches = {path: _match_export(ex, state, policy, cloud, cloud_by_id, pc_titles) for path, ex in exports}
    _separate_shared_cloud_rooms(exports, matches)
    known = catalog(root, snapshot) if policy.uses_people else {}  # 사람 규칙은 전에 본 대화까지 함께 본다
    unverified = policy.uses_people and marks.get("verified") is False
    _save_exports(root, exports, matches, state, policy, report, known, found, unverified)
    _fold_local_folders(root, state, cloud_by_id, policy, report, known)
    _flag_uncertain(state, pc_titles, report)
    _track_rooms(state, cloud, report)
    if policy.uses_people and marks:
        report.search_error = marks.get("error", "") if unverified else ""
        state["lastSearch"] = {"added": [{"title": t, "names": n} for t, n in report.by_search],
                               "failed": report.search_error or ("검색 확인을 하지 않음" if unverified else ""),
                               "skippedUnread": marks.get("skippedUnread", 0)}
        if not unverified:  # 검색까지 마쳤으면 전에 남긴 것은 더 볼 필요가 없다
            for old in (root / UNVERIFIED).glob("*.txt"):
                old.unlink()
    elif not policy.uses_people:
        state.pop("lastSearch", None)

    write_json(root / "state.json", state)
    # 저장하지 못해 _inbox에 남은 파일이 있으면 표시도 남긴다
    left = {p.name for p in inbox.glob("*.txt")}
    if left and marks:
        write_marks(inbox, marks | {"found": {n: sorted(v) for n, v in found.items() if n in left and v}})
    else:
        (inbox / SEARCH_MARKS).unlink(missing_ok=True)
    write_text(root / "report.md", report.markdown())
    build_index(root)
    return report
