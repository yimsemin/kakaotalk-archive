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
from .store import load_existing, save_room

Exports = list[tuple[Path, Export]]


def _same_room_key(ex: Export, path: Path) -> tuple:
    """같은 방의 내보내기는 이름과 가장 오래된 날의 메시지가 같다. 날짜가 없으면 파일마다 다른 방으로 본다."""
    if not ex.days:
        return (path.name,)
    first = next(iter(ex.days.values()))
    return (ex.title, tuple(m.key for m in first.messages))


def _read_inbox(inbox: Path) -> Exports:
    """_inbox의 내보내기를 읽는다. 순회 중 순서가 바뀌어 같은 방을 두 번 내보낸 경우는 더 긴 쪽만 남기고 다른 파일은 지운다."""
    exports: Exports = []
    best: dict[tuple, int] = {}
    for path in sorted(inbox.glob("*.txt")):
        ex = parse_export(path.read_text(encoding="utf-8"))
        key = _same_room_key(ex, path)
        if key not in best:
            best[key] = len(exports)
            exports.append((path, ex))
        elif ex.message_count > exports[best[key]][1].message_count:
            exports[best[key]][0].unlink()
            exports[best[key]] = (path, ex)
        else:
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


def _separate_shared_cloud_rooms(matches: dict[Path, Match]) -> None:
    """서로 다른 PC 방이 한 클라우드 방에 몰리면 섞이지 않게 모두 PC ID로 따로 저장하도록 바꾼다."""
    claimed: dict[str, list[Path]] = {}
    for path, m in matches.items():
        if m.room:
            claimed.setdefault(m.room.id, []).append(path)
    for paths in claimed.values():
        if len(paths) > 1:
            for path in paths:
                matches[path] = Match(None, None, "여러 PC 방이 같은 클라우드 방에 매칭되어 PC ID로 따로 저장")


def _save_exports(root: Path, exports: Exports, matches: dict[Path, Match], state: dict, policy: Policy, report: Report) -> None:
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
        if not policy.includes(room.id):
            report.excluded.append((room.id, room.title))
            path.unlink()
            continue
        added = save_room(root, room, ex, evidence, reason, local_id)
        if local_id:
            state["pc"][local_id] = {"title": title, "cloud": room.id if m.room is not None else None, "evidence": evidence}
        if m.room is None:
            report.local.append((title, reason))
        else:
            report.saved.append((room.id, room.title, added, evidence))
        path.unlink()


def _fold_local_folders(root: Path, state: dict, cloud_by_id: dict[str, CloudRoom], policy: Policy, report: Report) -> None:
    """나중에 클라우드 방으로 정해진 PC ID 폴더는 클라우드 폴더에 합쳐 없앤다."""
    for directory in sorted(root.glob(f"{PC_PREFIX}*_*")):
        local_id = directory.name.split("_", 1)[0]
        entry = state["pc"].get(local_id)
        room = cloud_by_id.get(entry["cloud"]) if entry and entry["cloud"] else None
        if directory.is_dir() and room is not None and policy.includes(room.id):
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

    exports = _read_inbox(root / "_inbox")
    legacy.migrate_ids(root, state, exports)
    pc_titles = _count_pc_titles(state, exports)
    matches = {path: _match_export(ex, state, policy, cloud, cloud_by_id, pc_titles) for path, ex in exports}
    _separate_shared_cloud_rooms(matches)
    _save_exports(root, exports, matches, state, policy, report)
    _fold_local_folders(root, state, cloud_by_id, policy, report)
    _flag_uncertain(state, pc_titles, report)
    _track_rooms(state, cloud, report)

    write_json(root / "state.json", state)
    write_text(root / "report.md", report.markdown())
    build_index(root)
    return report
