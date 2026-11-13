"""이전 버전이 만든 archive를 현재 형식으로 맞추는 코드. 모든 archive가 현재 형식이 된 것을 확인하면 이 모듈과 호출부(pipeline)를 지운다.

- 상태 파일(state.json)에 PC 방 기록(`pc`)이 없던 시절의 archive: 저장된 폴더에서 기록을 만든다.
- 입퇴장 줄까지 넣어 PC ID를 만들던 시절의 폴더: 새 산식의 ID로 옮긴다.
"""
from __future__ import annotations

from pathlib import Path

from .jsonio import read_json, write_json
from .naming import is_local_id
from .parser import Export
from .store import load_existing


def backfill_pc(root: Path, state: dict) -> None:
    """상태 파일에 PC 방 기록이 없으면 이미 저장된 폴더에서 만든다(PC ID 폴더를 먼저, 클라우드 폴더가 이기게)."""
    entries = []
    for manifest in root.glob("*/manifest.json"):
        m = read_json(manifest)
        local = is_local_id(m["id"])
        lid = m["id"] if local else load_existing(manifest.parent).local_id
        if lid:
            entries.append((local, lid, m))
    pc = state.setdefault("pc", {})
    for local, lid, m in sorted(entries, key=lambda e: not e[0]):
        pc[lid] = {"title": m["title"], "cloud": None if local else m["id"], "evidence": m.get("matchEvidence") or ""}


def migrate_ids(root: Path, state: dict, exports: list[tuple[Path, Export]]) -> None:
    """이전 산식의 PC ID로 저장된 방을 새 ID로 옮긴다. 이름이 같은 방만 옮겨 다른 방과 섞이지 않게 한다."""
    for _, ex in exports:
        new, old = ex.local_id, ex.id_with_system_lines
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
            data = read_json(manifest)
            if data["id"] == old and data["title"] == ex.title:
                data["id"] = new
                write_json(manifest, data)
                directory.rename(target)
