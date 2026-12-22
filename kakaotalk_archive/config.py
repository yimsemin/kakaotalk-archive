"""사용자 설정(config.local.toml). 알 수 없는 키·잘못된 값은 조용히 넘기지 않고 오류로 알린다. 예시는 config.example.toml."""
from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .jsonio import write_text

_SECTIONS = {"backup": {"mode", "exclude", "allow", "people", "together"}, "match": None, "walk": {"pinned_rows"}, "cleanup": {"allow"}, "archive": {"path"}, "schedule": {"time", "read_unread"}}  # None: 키가 자유로운 표


TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


class ConfigError(ValueError):
    pass


@dataclass
class Policy:
    """어느 방을 백업할지. exclude(방 ID)는 항상 건너뛴다. 그 밖에는 mode "all"이면 모두,
    mode "allow"면 allow(방 ID)에 있거나 사람 조건에 맞는 방만 백업한다. 사람 조건은 people의 이름 하나하나와
    together의 묶음(그 사람들이 모두 있음)이며, 조건끼리는 '또는'이다.
    match: 사용자가 정한 PC 방→클라우드 방 대응(키는 보고서의 PC 방 ID, 값은 클라우드 방 ID 또는 "none"=PC 전용).
    pinned_rows: 목록 맨 위에 고정(핀)한 방의 수. 최근 순서가 아니라서 순회의 멈춤 판단에서 뺀다.
    cleanup_allow: 톡클라우드 휴지통 정리(cleanup)를 허용하는 방 ID. 여기 없는 방은 정리하지 않는다.
    archive: 백업 폴더. 비어 있으면 기본값 archive(읽는 곳은 location.py).
    schedule_time: 예약 실행 시각 "HH:MM"(비어 있으면 끔), schedule_read_unread: 예약 실행에서 안읽은 방도 여는가."""

    mode: str = "all"
    exclude: set[str] = field(default_factory=set)
    allow: set[str] = field(default_factory=set)
    match: dict[str, str] = field(default_factory=dict)
    pinned_rows: int = 0
    cleanup_allow: set[str] = field(default_factory=set)
    archive: str = ""
    people: set[str] = field(default_factory=set)
    together: set[tuple[str, ...]] = field(default_factory=set)  # 묶음 안의 이름은 정렬해 둔다
    schedule_time: str = ""
    schedule_read_unread: bool = False

    @property
    def rules(self) -> list[tuple[str, ...]]:
        return sorted({(name,) for name in self.people} | self.together)

    @property
    def uses_people(self) -> bool:
        return self.mode == "allow" and bool(self.rules)

    def matched(self, people) -> list[tuple[str, ...]]:
        """people이 있는 방에 맞는 사람 조건."""
        return [rule for rule in self.rules if set(rule) <= set(people)]

    def includes(self, room_id: str, people: set[str] | tuple = (), aliases: set[str] | tuple = ()) -> bool:
        """people: 이 방에서 대화한 사람, aliases: 같은 방의 PC ID."""
        ids = {room_id, *aliases}
        if ids & self.exclude:
            return False
        return self.mode == "all" or bool(ids & self.allow) or bool(self.matched(people))


def _id_list(table: dict, key: str, where: str, what: str = "방 ID") -> set[str]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{where} {key}는 {what} 문자열의 목록이어야 합니다")
    return set(value)


def _groups(table: dict) -> set[tuple[str, ...]]:
    value = table.get("together", [])
    if not isinstance(value, list) or not all(isinstance(g, list) and g and all(isinstance(v, str) for v in g) for g in value):
        raise ConfigError('[backup] together는 사람 이름 목록의 목록이어야 합니다. 예: [["철수", "민수"]]')
    return {tuple(sorted(set(g))) for g in value}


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
    archive = data.get("archive", {}).get("path", "")
    if not isinstance(archive, str):
        raise ConfigError(f"{path}: [archive] path는 폴더 경로 문자열이어야 합니다")
    schedule = data.get("schedule", {})
    at, read_unread = schedule.get("time", ""), schedule.get("read_unread", False)
    if not isinstance(at, str) or (at and not TIME.fullmatch(at)):
        raise ConfigError(f'{path}: [schedule] time은 "HH:MM"(24시간) 또는 ""이어야 합니다')
    if not isinstance(read_unread, bool):
        raise ConfigError(f"{path}: [schedule] read_unread는 true 또는 false여야 합니다")
    return Policy(mode, _id_list(backup, "exclude", "[backup]"), _id_list(backup, "allow", "[backup]"), dict(match), pinned, _id_list(cleanup, "allow", "[cleanup]"), archive,
                  _id_list(backup, "people", "[backup]", "사람 이름"), _groups(backup), at, read_unread)


_ANY_HEADER = re.compile(r"^\s*\[")
_STRING = r""""(?:\\.|[^"\\\n])*"|'[^'\n]*'"""
_SCALAR = rf"""(?:true|false|\d+|{_STRING})"""
_FLAT = rf"""\[(?:[\s,]|#[^\n]*|{_STRING})*\]"""
_ARRAY = rf"""\[(?:[\s,]|#[^\n]*|{_STRING}|{_FLAT})*\]"""  # 문자열 목록이나 그 목록의 목록(여러 줄 가능)


def _set_value(text: str, section: str, key: str, literal: str, pattern: str) -> str:
    """설정 내용의 [section] key를 literal로 바꾼다. 같은 줄의 주석과 다른 항목은 그대로 두고, 없으면 만든다."""
    header = re.search(rf"^[ \t]*\[{section}\][ \t]*(#.*)?$", text, re.MULTILINE)
    if header is None:
        return text + ("\n" if text else "") + f"[{section}]\n{key} = {literal}\n"
    body = header.end() + 1
    following = re.compile(r"^[ \t]*\[", re.MULTILINE).search(text, body)
    end = following.start() if following else len(text)
    found = re.compile(rf"^([ \t]*{key}[ \t]*=[ \t]*){pattern}", re.MULTILINE).search(text, body, end)
    if found is None:
        return text[:body] + f"{key} = {literal}\n" + text[body:]
    return text[:found.start()] + found[1] + literal + text[found.end():]


def _save_values(path: Path, section: str, values: dict[str, int | str | list]) -> None:
    """설정 파일의 [section] 값들을 바꾼다. 결과가 올바른 설정이 아니면 쓰지 않고 오류로 알린다."""
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    text = "\n".join(old.splitlines()) + "\n" if old else ""
    for key, value in values.items():
        literal = json.dumps(value, ensure_ascii=False)  # 정수·문자열·문자열 목록은 TOML에서도 같은 표기다
        text = _set_value(text, section, key, literal, _ARRAY if isinstance(value, list) else _SCALAR)
    try:
        saved = tomllib.loads(text).get(section, {})
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}를 고칠 수 없습니다(형식 오류: {exc}). 파일을 직접 확인하세요") from exc
    for key, value in values.items():
        if saved.get(key) != value:
            raise ConfigError(f"{path}의 [{section}] {key}를 자동으로 바꿀 수 없습니다. 파일을 직접 고치세요")
    if text != old:
        write_text(path, text)


def save_pinned_rows(path: Path, value: int) -> None:
    _save_values(path, "walk", {"pinned_rows": value})


def save_archive_path(path: Path, value: str) -> None:
    _save_values(path, "archive", {"path": value})


def save_schedule(path: Path, at: str, read_unread: bool) -> None:
    _save_values(path, "schedule", {"time": at, "read_unread": read_unread})


def save_backup(path: Path, policy: Policy) -> None:
    """방 선택(`[backup]`)을 저장한다."""
    _save_values(path, "backup", {"mode": policy.mode, "exclude": sorted(policy.exclude), "allow": sorted(policy.allow), "people": sorted(policy.people),
                                    "together": [list(group) for group in sorted(policy.together)]})
