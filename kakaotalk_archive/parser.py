"""카카오톡 PC 대화 내보내기 텍스트의 파싱·병합·재출력."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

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
    def attachment_names(self) -> set[str]:
        names = set()
        for day in self.days.values():
            for m in day.messages:
                if m.sender is not None and (hit := FILE_LINE.match(m.lines[0])):
                    names.add(hit.group(1))
        return names

    @property
    def local_id(self) -> str | None:
        """클라우드 ID가 없는 방의 고정 ID. 가장 오래된 날의 앞쪽 메시지로 만들고 방 이름은 쓰지 않는다(이름이 바뀌어도 유지)."""
        if not self.days:
            return None
        iso, day = next(iter(self.days.items()))
        basis = "\n".join([iso, *(repr(m.key) for m in day.messages[:3])])
        return "pc-" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]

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
        ka, kb = [m.key for m in a.messages], [m.key for m in b.messages]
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
