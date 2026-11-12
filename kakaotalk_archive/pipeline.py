"""받은 내보내기(_inbox)를 매칭해 방별 폴더에 저장하고 보고서를 만든다."""
from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .matcher import BACKUP_TYPES, CloudRoom, Match, load_snapshot, match_room
from .parser import Export, parse_export
from .store import save_room


@dataclass
class Policy:
    """mode "all": 제외 목록(방 ID)만 건너뜀. mode "allow": 허용 목록(방 ID)만 백업."""

    mode: str = "all"
    exclude: set[str] = field(default_factory=set)
    allow: set[str] = field(default_factory=set)

    def includes(self, room_id: str) -> bool:
        if self.mode == "allow":
            return room_id in self.allow
        return room_id not in self.exclude


def load_policy(path: Path) -> Policy:
    if not path.exists():
        return Policy()
    table = tomllib.loads(path.read_text(encoding="utf-8")).get("backup", {})
    mode = table.get("mode", "all")
    if mode not in ("all", "allow"):
        raise SystemExit(f"{path}: [backup] mode는 'all' 또는 'allow'여야 합니다")
    return Policy(mode, set(table.get("exclude", [])), set(table.get("allow", [])))


@dataclass
class Report:
    saved: list[tuple[str, str, int, str]] = field(default_factory=list)  # (ID, 제목, 늘어난 메시지, 근거)
    excluded: list[tuple[str, str]] = field(default_factory=list)
    unclassified: list[tuple[str, str]] = field(default_factory=list)  # (제목, 사유)
    new_rooms: list[str] = field(default_factory=list)
    removed_rooms: list[str] = field(default_factory=list)
    renamed_rooms: list[tuple[str, str]] = field(default_factory=list)

    def markdown(self) -> str:
        out = [f"# 백업 보고서 ({datetime.now():%Y-%m-%d %H:%M})", ""]
        out.append(f"- 저장 {len(self.saved)}개 방, 새 메시지 {sum(s[2] for s in self.saved)}건")
        out.append(f"- 분류 불가 {len(self.unclassified)}개 (백업하지 않음)")
        out.append(f"- 설정으로 제외 {len(self.excluded)}개")
        out.append(f"- 클라우드 방 목록 변화: 새 {len(self.new_rooms)}, 사라짐 {len(self.removed_rooms)}, 이름 변경 {len(self.renamed_rooms)}")
        for heading, rows in (
            ("분류 불가", [f"{t} — {r}" for t, r in self.unclassified]),
            ("새 클라우드 방", self.new_rooms),
            ("사라진 클라우드 방", self.removed_rooms),
            ("이름이 바뀐 방", [f"{a} → {b}" for a, b in self.renamed_rooms]),
        ):
            if rows:
                out += ["", f"## {heading}", *[f"- {row}" for row in rows]]
        return "\n".join(out) + "\n"


def _track_rooms(root: Path, cloud: list[CloudRoom], report: Report) -> None:
    state_path = root / "state.json"
    known = json.loads(state_path.read_text(encoding="utf-8"))["rooms"] if state_path.exists() else {}
    now = {r.id: r.title for r in cloud if r.chat_type in BACKUP_TYPES}
    if known:  # 첫 실행은 전부 새 방이므로 비교하지 않는다
        report.new_rooms = [t for i, t in now.items() if i not in known]
        report.removed_rooms = [t for i, t in known.items() if i not in now]
        report.renamed_rooms = [(known[i], t) for i, t in now.items() if i in known and known[i] != t]
    state_path.write_text(json.dumps({"rooms": now}, ensure_ascii=False, indent=2), encoding="utf-8")


def _same_room_key(ex: Export, path: Path) -> tuple:
    """같은 방의 내보내기는 이름과 가장 오래된 날의 메시지가 같다. 날짜가 없으면 파일마다 다른 방으로 본다."""
    if not ex.days:
        return (path.name,)
    first = next(iter(ex.days.values()))
    return (ex.title, tuple(m.key for m in first.messages))


def process_inbox(root: Path, snapshot: Path, policy: Policy) -> Report:
    cloud = load_snapshot(snapshot)
    report = Report()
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

    title_count: dict[str, int] = {}
    for _, ex in exports:
        title_count[ex.title or ""] = title_count.get(ex.title or "", 0) + 1

    matches: dict[Path, Match] = {}
    for path, ex in exports:
        title = ex.title or ""
        if not title:
            matches[path] = Match(None, None, "내보내기 첫 줄에서 방 이름을 읽지 못함")
            continue
        m = match_room(title, ex.attachment_names, cloud, title_count[title])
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
                matches[path] = Match(None, None, "여러 PC 방이 같은 클라우드 방에 매칭됨")

    for path, ex in exports:
        m = matches[path]
        if m.room is None:
            report.unclassified.append((ex.title or path.name, m.reason))
        elif not policy.includes(m.room.id):
            report.excluded.append((m.room.id, m.room.title))
            path.unlink()
        else:
            added = save_room(root, m.room, ex, m.evidence or "")
            report.saved.append((m.room.id, m.room.title, added, m.evidence or ""))
            path.unlink()

    _track_rooms(root, cloud, report)
    (root / "report.md").write_text(report.markdown(), encoding="utf-8")
    return report
