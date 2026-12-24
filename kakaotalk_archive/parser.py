"""카카오톡 PC 대화 내보내기 텍스트의 파싱·병합·재출력."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher

from .naming import PC_PREFIX

# 날짜 구분선은 요일까지 포함한 형식만 인식한다(구분선을 흉내 낸 본문 줄 방지).
SEPARATOR = re.compile(r"^-{15} (\d{4})년 (\d{1,2})월 (\d{1,2})일 [월화수목금토일]요일 -{15}$")
HEADER = re.compile(r"^\[(.*?)\] \[((?:오전|오후) \d{1,2}:\d{2})\](?: (.*))?$")
FILE_LINE = re.compile(r"^파일: (.+)$")
TITLE_SUFFIXES = (" 님과 카카오톡 대화", " 카카오톡 대화")


@dataclass(frozen=True)
class Message:
    """sender가 None이면 보낸 사람 표기가 없는 줄(입퇴장 등 시스템 줄)이다."""

    sender: str | None
    clock: str | None
    lines: tuple[str, ...]

    @property
    def key(self) -> tuple:
        return (self.sender, self.clock, self.lines)

    @property
    def merge_key(self) -> tuple:
        """병합할 때 같은 메시지인지 보는 키. 날의 마지막 메시지는 다음 날짜 구분선이 생긴 뒤 내보내면 끝에 빈 줄이 붙기도 해서 끝의 빈 줄은 보지 않는다."""
        end = len(self.lines)
        while end > 1 and not self.lines[end - 1]:
            end -= 1
        return (self.sender, self.clock, self.lines[:end])

    def render(self) -> str:
        if self.sender is None:
            return "\n".join(self.lines)
        first = f"[{self.sender}] [{self.clock}] {self.lines[0]}"  # 내용이 비어도 내보내기처럼 뒤 공백을 둔다
        return "\n".join((first, *self.lines[1:]))


@dataclass
class Day:
    separator: str
    messages: list[Message] = field(default_factory=list)


@dataclass
class Export:
    title: str | None = None
    saved_at: str | None = None
    days: dict[str, Day] = field(default_factory=dict)  # ISO 날짜 → Day (날짜순)

    @property
    def message_count(self) -> int:
        return sum(len(d.messages) for d in self.days.values())

    @property
    def has_body(self) -> bool:
        """보낸 사람이 있는 메시지가 하나라도 있는가(입퇴장 같은 시스템 줄만 있으면 False)."""
        return any(m.sender is not None for d in self.days.values() for m in d.messages)

    @property
    def attachment_names(self) -> set[str]:
        names = set()
        for day in self.days.values():
            for m in day.messages:
                if m.sender is not None and (hit := FILE_LINE.match(m.lines[0])):
                    names.add(hit.group(1))
        return names

    @staticmethod
    def _pc_id(iso: str, messages: list[Message]) -> str:
        basis = "\n".join([iso, *(repr(m.key) for m in messages[:3])])
        return PC_PREFIX + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]

    @property
    def local_id(self) -> str | None:
        """클라우드 ID가 없는 방의 고정 ID. 보낸 사람이 있는 메시지가 처음 나오는 날의 앞쪽 메시지로 만들고
        방 이름은 쓰지 않는다(이름이 바뀌어도 유지). 입퇴장 줄은 방마다 같을 수 있어 뺀다.
        메시지 본문이 하나도 없으면 입퇴장 줄까지 포함한 `id_with_system_lines`와 같다."""
        for iso, day in self.days.items():
            body = [m for m in day.messages if m.sender is not None]
            if body:
                return self._pc_id(iso, body)
        return self.id_with_system_lines

    @property
    def id_with_system_lines(self) -> str | None:
        """가장 오래된 날의 앞쪽 3개 줄(입퇴장 줄 포함)로 만든 ID. 본문이 없는 방의 ID이자 이전 산식의 ID(legacy.py가 옛 폴더를 옮길 때 쓴다)."""
        if not self.days:
            return None
        iso, day = next(iter(self.days.items()))
        return self._pc_id(iso, day.messages)

    @property
    def date_range(self) -> tuple[str, str] | None:
        return (min(self.days), max(self.days)) if self.days else None


def parse_export(text: str) -> Export:
    """내보내기 텍스트(또는 월별 파일을 이어 붙인 텍스트)를 읽는다. 머리말이 없어도 된다."""
    out = Export()
    preamble: list[str] = []
    day: Day | None = None
    pending: list | None = None  # [sender, clock, lines]

    def flush() -> None:
        nonlocal pending
        if pending is not None and day is not None:
            day.messages.append(Message(pending[0], pending[1], tuple(pending[2])))
        pending = None

    for line in text.lstrip("﻿").splitlines():
        sep = SEPARATOR.match(line)
        if sep:
            flush()
            iso = f"{int(sep[1]):04d}-{int(sep[2]):02d}-{int(sep[3]):02d}"
            day = out.days.setdefault(iso, Day(line))
            continue
        if day is None:
            preamble.append(line)
            continue
        head = HEADER.match(line)
        if head:
            flush()
            pending = [head[1], head[2], [head[3] or ""]]
        elif pending is not None:
            pending[2].append(line)
        else:
            pending = [None, None, [line]]  # 날짜 구분선 직후의 줄(원문 보존을 위해 빈 줄도 둔다)
    flush()

    lines = [x for x in preamble if x.strip()]
    for line in lines:
        if line.startswith("저장한 날짜 :"):
            out.saved_at = line.split(":", 1)[1].strip()
        elif out.title is None:
            out.title = line.strip()
            for suffix in TITLE_SUFFIXES:
                if out.title.endswith(suffix):
                    out.title = out.title[: -len(suffix)]
                    break
    out.days = dict(sorted(out.days.items()))
    return out


def merge(old: Export, new: Export) -> Export:
    """날짜별로 두 내보내기를 합친다. 한쪽에만 있는 메시지도 버리지 않는다."""
    merged = Export(title=new.title or old.title, saved_at=new.saved_at or old.saved_at)
    for iso in sorted(set(old.days) | set(new.days)):
        a, b = old.days.get(iso), new.days.get(iso)
        if a is None or b is None:
            merged.days[iso] = a or b
            continue
        ka, kb = [m.merge_key for m in a.messages], [m.merge_key for m in b.messages]
        msgs: list[Message] = []
        for tag, i1, i2, j1, j2 in SequenceMatcher(None, ka, kb, autojunk=False).get_opcodes():
            if tag == "equal":
                msgs += b.messages[j1:j2]
            else:  # 한쪽에만 있는 구간: 옛 것 다음에 새 것
                msgs += a.messages[i1:i2] + b.messages[j1:j2]
        merged.days[iso] = Day(b.separator, msgs)
    return merged


def render_months(export: Export) -> dict[str, str]:
    """'YYYY-MM' → 해당 월 파일 내용(내보내기와 같은 형식, 머리말 없음)."""
    months: dict[str, list[str]] = {}
    for iso, day in export.days.items():
        chunk = months.setdefault(iso[:7], [])
        chunk.append(day.separator)
        chunk += [m.render() for m in day.messages]
    return {month: "\n".join(chunk) + "\n" for month, chunk in months.items()}


_CLOCK = re.compile(r"^(오전|오후) (\d{1,2}):(\d{2})$")


def clock_to_hm(clock: str) -> tuple[int, int]:
    """'오전 9:05' → (9, 5), '오후 12:30' → (12, 30), '오전 12:05' → (0, 5)."""
    m = _CLOCK.match(clock)
    if not m:
        raise ValueError(clock)
    return int(m[2]) % 12 + (12 if m[1] == "오후" else 0), int(m[3])


def newest_message_time(text: str, require_separator: bool = False) -> datetime | None:
    """내보내기 텍스트(끝부분만이어도 됨)에서 가장 최근 메시지의 시각. 메시지가 없으면 None.
    require_separator: 날짜 구분선이 하나도 없으면(끝부분이 너무 짧음) None을 돌려준다."""
    text = text.replace("\r\n", "\n")  # Windows가 만든 파일은 줄 끝이 \r\n이다
    sep_re = re.compile(SEPARATOR.pattern, re.MULTILINE)
    head_re = re.compile(HEADER.pattern, re.MULTILINE)
    seps = list(sep_re.finditer(text))
    if require_separator and not seps:
        return None
    for i in range(len(seps) - 1, -1, -1):
        end = seps[i + 1].start() if i + 1 < len(seps) else len(text)
        heads = list(head_re.finditer(text, seps[i].end(), end))
        if heads:
            hour, minute = clock_to_hm(heads[-1].group(2))
            return datetime(int(seps[i][1]), int(seps[i][2]), int(seps[i][3]), hour, minute)
    return None


def newest_message_time_of_file(path) -> datetime | None:
    """큰 내보내기 파일은 끝부분만 읽는다. 끝부분에서 못 찾으면 읽는 크기를 두 배로 늘린다."""
    size = path.stat().st_size
    window = 1 << 16
    while True:
        with open(path, "rb") as fh:
            fh.seek(max(0, size - window))
            text = fh.read().decode("utf-8", errors="replace")
        found = newest_message_time(text, require_separator=window < size)
        if found is not None or window >= size:
            return found
        window *= 2
