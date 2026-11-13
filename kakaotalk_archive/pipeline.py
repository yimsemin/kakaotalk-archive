"""받은 내보내기(_inbox)를 매칭해 방별 폴더에 저장하고 보고서를 만든다."""
from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .index import build_index
from .matcher import BACKUP_TYPES, CloudRoom, Match, load_snapshot, match_room
from .parser import Export, parse_export
from .store import load_existing, save_room


@dataclass
class Policy:
    """mode "all": 제외 목록(방 ID)만 건너뜀. mode "allow": 허용 목록(방 ID)만 백업.
    match: 사용자가 정한 PC 방→클라우드 방 대응(키는 보고서의 PC 방 ID, 값은 클라우드 방 ID 또는 "none"=PC 전용)."""

    mode: str = "all"
    exclude: set[str] = field(default_factory=set)
    allow: set[str] = field(default_factory=set)
    match: dict[str, str] = field(default_factory=dict)
    pinned_rows: int = 0  # 목록 맨 위에 고정(핀)한 방의 수. 최근 순서가 아니라서 순회의 멈춤 판단에서 뺀다([walk] pinned_rows)

    def includes(self, room_id: str) -> bool:
        if self.mode == "allow":
            return room_id in self.allow
        return room_id not in self.exclude


def load_policy(path: Path) -> Policy:
    if not path.exists():
        return Policy()
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    table = data.get("backup", {})
    mode = table.get("mode", "all")
    if mode not in ("all", "allow"):
        raise SystemExit(f"{path}: [backup] mode는 'all' 또는 'allow'여야 합니다")
    return Policy(mode, set(table.get("exclude", [])), set(table.get("allow", [])), dict(data.get("match", {})), int(data.get("walk", {}).get("pinned_rows", 0)))


@dataclass
class Report:
    saved: list[tuple[str, str, int, str]] = field(default_factory=list)  # (ID, 제목, 늘어난 메시지, 근거)
    local: list[tuple[str, str]] = field(default_factory=list)  # 클라우드에 없어 PC ID로 저장한 방 (제목, 사유)
    excluded: list[tuple[str, str]] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # 저장하지 못한 방 (제목, 사유)
    empty: list[str] = field(default_factory=list)  # 메시지 본문이 없어(비었거나 입퇴장 기록만) 저장하지 않은 PC 전용 방
    new_rooms: list[str] = field(default_factory=list)
    removed_rooms: list[str] = field(default_factory=list)
    renamed_rooms: list[tuple[str, str]] = field(default_factory=list)
    merged_local: int = 0  # 클라우드 방으로 합쳐 정리한 PC ID 폴더 수
    uncertain: list[tuple[str, str]] = field(default_factory=list)  # (제목, PC 방 ID) 이름이 같은 PC 방이 여럿이라 이름만으로 맞춘 매칭이 불확실한 방

    def markdown(self) -> str:
        out = [f"# 백업 보고서 ({datetime.now():%Y-%m-%d %H:%M})", ""]
        out.append(f"- 저장 {len(self.saved)}개 방, 새 메시지 {sum(s[2] for s in self.saved)}건")
        out.append(f"- 클라우드에 없어 PC ID로 저장 {len(self.local)}개 방")
        out.append(f"- 저장하지 못함 {len(self.skipped)}개 방, 내용 없어 저장 안 함 {len(self.empty)}개 방")
        out.append(f"- 매칭이 불확실한 방 {len(self.uncertain)}개, 합쳐 정리한 PC ID 폴더 {self.merged_local}개")
        out.append(f"- 설정으로 제외 {len(self.excluded)}개")
        out.append(f"- 클라우드 방 목록 변화: 새 {len(self.new_rooms)}, 사라짐 {len(self.removed_rooms)}, 이름 변경 {len(self.renamed_rooms)}")
        for heading, rows in (
            ("클라우드에 없어 PC ID로 저장한 방", [f"{t} — {r}" for t, r in self.local]),
            ("저장하지 못한 방", [f"{t} — {r}" for t, r in self.skipped]),
            ("내용이 없어 저장하지 않은 방(비었거나 입퇴장 기록만 있는 PC 전용 방)", self.empty),
            ('매칭이 불확실한 방(이름이 같은 PC 방이 여럿, 파일명 근거 없음). 맞는 클라우드 방을 아시면 config.local.toml의 [match]에 `<PC 방 ID> = "<클라우드 방 ID>"`(PC 전용이면 "none")를 적으세요',
             [f"{t} ({lid})" for t, lid in self.uncertain]),
            ("새 클라우드 방", self.new_rooms),
            ("사라진 클라우드 방", self.removed_rooms),
            ("이름이 바뀐 방", [f"{a} → {b}" for a, b in self.renamed_rooms]),
        ):
            if rows:
                out += ["", f"## {heading}", *[f"- {row}" for row in rows]]
        return "\n".join(out) + "\n"


def _load_state(root: Path) -> dict:
    path = root / "state.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _backfill_pc(root: Path, state: dict) -> None:
    """상태 파일에 PC 방 기록이 없으면 이미 저장된 폴더에서 만든다(PC ID 폴더를 먼저, 클라우드 폴더가 이기게)."""
    entries = []
    for manifest in root.glob("*/manifest.json"):
        m = json.loads(manifest.read_text(encoding="utf-8"))
        is_local = m["id"].startswith("pc-")
        lid = m["id"] if is_local else load_existing(manifest.parent).local_id
        if lid:
            entries.append((is_local, lid, m))
    pc = state.setdefault("pc", {})
    for is_local, lid, m in sorted(entries, key=lambda e: not e[0]):
        pc[lid] = {"title": m["title"], "cloud": None if is_local else m["id"], "evidence": m.get("matchEvidence") or ""}


def _migrate_ids(root: Path, state: dict, exports: list[tuple[Path, Export]]) -> None:
    """이전 산식의 PC ID로 저장된 방을 새 ID로 옮긴다. 이름이 같은 방만 옮겨 다른 방과 섞이지 않게 한다."""
    for _, ex in exports:
        new, old = ex.local_id, ex.legacy_local_id
        if not new or new == old:
            continue
        entry = state["pc"].get(old)
        if entry and entry["title"] == ex.title and new not in state["pc"]:
            state["pc"][new] = state["pc"].pop(old)
        for directory in root.glob(f"{old}_*"):
            manifest = directory / "manifest.json"
            target = root / (new + directory.name[len(old):])
            if not manifest.exists() or target.exists():
                continue
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if data["id"] == old and data["title"] == ex.title:
                data["id"] = new
                manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                directory.rename(target)


def _track_rooms(state: dict, cloud: list[CloudRoom], report: Report) -> None:
    known = state.get("rooms", {})
    now = {r.id: r.title for r in cloud if r.chat_type in BACKUP_TYPES}
    if known:  # 첫 실행은 전부 새 방이므로 비교하지 않는다
        report.new_rooms = [t for i, t in now.items() if i not in known]
        report.removed_rooms = [t for i, t in known.items() if i not in now]
        report.renamed_rooms = [(known[i], t) for i, t in now.items() if i in known and known[i] != t]
    state["rooms"] = now


def _same_room_key(ex: Export, path: Path) -> tuple:
    """같은 방의 내보내기는 이름과 가장 오래된 날의 메시지가 같다. 날짜가 없으면 파일마다 다른 방으로 본다."""
    if not ex.days:
        return (path.name,)
    first = next(iter(ex.days.values()))
    return (ex.title, tuple(m.key for m in first.messages))


def process_inbox(root: Path, snapshot: Path, policy: Policy) -> Report:
    root.mkdir(parents=True, exist_ok=True)
    cloud = load_snapshot(snapshot)
    cloud_by_id = {r.id: r for r in cloud}
    report = Report()
    state = _load_state(root)
    if "pc" not in state:
        _backfill_pc(root, state)
    inbox = sorted((root / "_inbox").glob("*.txt"))
    exports: list[tuple[Path, Export]] = []
    best: dict[tuple, int] = {}
    for p in inbox:
        ex = parse_export(p.read_text(encoding="utf-8"))
        same_room = _same_room_key(ex, p)
        if same_room in best:  # 순회 중 순서가 바뀌어 같은 방을 두 번 내보낸 경우: 더 긴 쪽만 쓴다
            i = best[same_room]
            if ex.message_count > exports[i][1].message_count:
                exports[i][0].unlink()
                exports[i] = (p, ex)
            else:
                p.unlink()
            continue
        best[same_room] = len(exports)
        exports.append((p, ex))

    _migrate_ids(root, state, exports)

    # 순회를 나눠서 해도 같은 이름의 PC 방 수를 알 수 있게 이전 실행에서 본 방까지 센다
    pc_titles: dict[str, set[str]] = {}
    for lid, entry in state["pc"].items():
        pc_titles.setdefault(entry["title"], set()).add(lid)
    for _, ex in exports:
        if ex.local_id:
            pc_titles.setdefault(ex.title or "", set()).add(ex.local_id)

    matches: dict[Path, Match] = {}
    for path, ex in exports:
        title = ex.title or ""
        if ex.local_id in policy.match:  # 사용자가 정한 대응이 가장 우선한다
            chosen = policy.match[ex.local_id]
            if chosen == "none":
                matches[path] = Match(None, None, "사용자 설정으로 PC 전용")
            elif chosen in cloud_by_id:
                matches[path] = Match(cloud_by_id[chosen], "config", "")
            else:
                matches[path] = Match(None, None, "설정의 클라우드 방 ID를 스냅샷에서 찾지 못함")
            continue
        known = state["pc"].get(ex.local_id) if ex.local_id else None
        if known and known["cloud"] in cloud_by_id:  # 이전 실행에서 정한 방은 이름이 같은 방이 새로 보여도 그대로 쓴다
            matches[path] = Match(cloud_by_id[known["cloud"]], known["evidence"], "")
            continue
        if not title:
            matches[path] = Match(None, None, "내보내기 첫 줄에서 방 이름을 읽지 못함")
            continue
        m = match_room(title, ex.attachment_names, cloud, len(pc_titles.get(title, ())) or 1)
        if m.room and m.room.chat_type not in BACKUP_TYPES:
            m = Match(None, None, f"백업 대상이 아닌 방 종류({m.room.chat_type})")
        matches[path] = m

    claimed: dict[str, list[Path]] = {}
    for path, m in matches.items():
        if m.room:
            claimed.setdefault(m.room.id, []).append(path)
    for paths in claimed.values():
        if len(paths) > 1:  # 서로 다른 PC 방이 한 클라우드 방에 몰리면 섞이지 않게 멈춘다
            for path in paths:
                matches[path] = Match(None, None, "여러 PC 방이 같은 클라우드 방에 매칭되어 PC ID로 따로 저장")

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
        (report.local if m.room is None else report.saved).append(
            (title, reason) if m.room is None else (room.id, room.title, added, evidence)
        )
        path.unlink()

    for directory in sorted(root.glob("pc-*_*")):  # 나중에 클라우드 방으로 정해진 PC ID 폴더는 합쳐 없앤다
        entry = state["pc"].get(directory.name.split("_", 1)[0])
        room = cloud_by_id.get(entry["cloud"]) if entry and entry["cloud"] else None
        if directory.is_dir() and room is not None and policy.includes(room.id):
            save_room(root, room, load_existing(directory), entry["evidence"], "", directory.name.split("_", 1)[0])
            report.merged_local += 1
    for lid, entry in state["pc"].items():
        if entry["cloud"] and entry["evidence"] == "unique-title" and len(pc_titles.get(entry["title"], ())) > 1:
            report.uncertain.append((entry["title"], lid))

    _track_rooms(state, cloud, report)
    (root / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    (root / "report.md").write_text(report.markdown(), encoding="utf-8")
    build_index(root)
    return report
