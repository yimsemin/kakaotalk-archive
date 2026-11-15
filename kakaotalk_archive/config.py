"""사용자 설정(config.local.toml). 알 수 없는 키·잘못된 값은 조용히 넘기지 않고 오류로 알린다. 예시는 config.example.toml."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

_SECTIONS = {"backup": {"mode", "exclude", "allow"}, "match": None, "walk": {"pinned_rows"}, "cleanup": {"allow"}}  # None: 키가 자유로운 표


class ConfigError(ValueError):
    pass


@dataclass
class Policy:
    """mode "all": 제외 목록(방 ID)만 건너뜀. mode "allow": 허용 목록(방 ID)만 백업.
    match: 사용자가 정한 PC 방→클라우드 방 대응(키는 보고서의 PC 방 ID, 값은 클라우드 방 ID 또는 "none"=PC 전용).
    pinned_rows: 목록 맨 위에 고정(핀)한 방의 수. 최근 순서가 아니라서 순회의 멈춤 판단에서 뺀다.
    cleanup_allow: 톡클라우드 휴지통 정리(cleanup)를 허용하는 방 ID. 여기 없는 방은 정리하지 않는다."""

    mode: str = "all"
    exclude: set[str] = field(default_factory=set)
    allow: set[str] = field(default_factory=set)
    match: dict[str, str] = field(default_factory=dict)
    pinned_rows: int = 0
    cleanup_allow: set[str] = field(default_factory=set)

    def includes(self, room_id: str) -> bool:
        if self.mode == "allow":
            return room_id in self.allow
        return room_id not in self.exclude


def _id_list(table: dict, key: str, where: str) -> set[str]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{where} {key}는 방 ID 문자열의 목록이어야 합니다")
    return set(value)


def load_policy(path: Path) -> Policy:
    if not path.exists():
        return Policy()
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    for name, allowed in _SECTIONS.items():  # 이 도구가 쓰지 않는 다른 항목(예전 시험 방 목록 등)은 무시한다
        table = data.get(name, {})
        if not isinstance(table, dict):
            raise ConfigError(f"{path}: [{name}]은 표여야 합니다")
        unknown = set(table) - allowed if allowed is not None else set()
        if unknown:
            raise ConfigError(f"{path}: [{name}]의 알 수 없는 키 {', '.join(sorted(unknown))} (가능: {', '.join(sorted(allowed))})")
    backup, match, walk, cleanup = data.get("backup", {}), data.get("match", {}), data.get("walk", {}), data.get("cleanup", {})
    mode = backup.get("mode", "all")
    if mode not in ("all", "allow"):
        raise ConfigError(f"{path}: [backup] mode는 'all' 또는 'allow'여야 합니다")
    if not all(isinstance(v, str) for v in match.values()):
        raise ConfigError(f'{path}: [match]의 값은 클라우드 방 ID 문자열 또는 "none"이어야 합니다')
    pinned = walk.get("pinned_rows", 0)
    if not isinstance(pinned, int) or isinstance(pinned, bool) or pinned < 0:
        raise ConfigError(f"{path}: [walk] pinned_rows는 0 이상의 정수여야 합니다")
    return Policy(mode, _id_list(backup, "exclude", "[backup]"), _id_list(backup, "allow", "[backup]"), dict(match), pinned, _id_list(cleanup, "allow", "[cleanup]"))
