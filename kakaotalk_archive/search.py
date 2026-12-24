"""저장한 대화에서 낱말을 찾는다(읽기 전용, 접속하지 않음)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .jsonio import read_json
from .parser import clock_to_hm, parse_export

MONTH = re.compile(r"^\d{4}-\d{2}$")


@dataclass(frozen=True)
class Hit:
    at: datetime
    title: str
    sender: str
    text: str
    path: Path  # 대화가 들어 있는 월별 파일


def search(archive: Path, words: list[str], room: str | None = None, sender: str | None = None,
           since: datetime | None = None, until: datetime | None = None) -> list[Hit]:
    """모든 낱말이 한 메시지에 들어 있는 것을 최근 순으로 돌려준다. 대소문자는 가리지 않는다.
    room: 방 ID와 같거나 방 이름에 포함된 말, sender: 보낸 사람 이름에 포함된 말, since·until: 날짜(그날 포함)."""
    needles = [w.casefold() for w in words]
    first, last = since.date().isoformat() if since else "", until.date().isoformat() if until else "9999"
    hits = []
    for manifest in archive.glob("*/manifest.json"):
        info = read_json(manifest)
        title = info.get("title") or ""
        if room and room != info.get("id") and room.casefold() not in title.casefold():
            continue
        for path in (manifest.parent / "messages").glob("*.txt"):
            if not MONTH.match(path.stem) or not first[:7] <= path.stem <= last[:7]:
                continue
            text = path.read_text(encoding="utf-8")
            folded = text.casefold()
            if all(n in folded for n in needles):  # 낱말이 없는 파일은 해석하지 않는다
                hits += _in_month(text, path, title, needles, sender, first, last)
    return sorted(hits, key=lambda h: h.at, reverse=True)


def _in_month(text: str, path: Path, title: str, needles: list[str], sender: str | None, first: str, last: str) -> list[Hit]:
    hits = []
    for iso, day in parse_export(text).days.items():
        if not first <= iso <= last:
            continue
        for m in day.messages:
            if m.sender is None or sender and sender.casefold() not in m.sender.casefold():
                continue
            body = "\n".join(m.lines).strip()
            if all(n in body.casefold() for n in needles):
                hour, minute = clock_to_hm(m.clock)
                hits.append(Hit(datetime.fromisoformat(iso).replace(hour=hour, minute=minute), title, m.sender, body, path))
    return hits
