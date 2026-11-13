"""백업 검증: 방별로 메시지·첨부를 대조해 일치 / 의심 / 판정 불가로 보고한다(읽기 전용)."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .naming import split_original
from .parser import FILE_LINE, clock_to_hm
from .store import load_existing

OK, SUSPECT, UNDECIDABLE = "일치", "의심", "판정 불가"
_PHOTO = re.compile(r"^사진(?: (\d+)장)?$")
_STORED_NAME = re.compile(r"^\d{8}-\d{6}_[0-9a-f]+_?")
MEDIA_SLACK = (0, -1, 1)  # 사진 줄의 시각과 클라우드 생성 시각이 이 분 수만큼 어긋나도 같은 사진으로 본다


@dataclass
class RoomResult:
    id: str
    title: str
    status: str = OK
    suspects: list[str] = field(default_factory=list)  # 의심 사유(건수가 있는 항목은 예시 포함)
    notes: list[str] = field(default_factory=list)  # 판정 불가 사유·참고

    def suspect(self, text: str) -> None:
        self.suspects.append(text)
        self.status = SUSPECT

    def undecidable(self, text: str) -> None:
        self.notes.append(text)
        if self.status == OK:
            self.status = UNDECIDABLE


def _sample(items, limit: int = 3) -> str:
    items = sorted(items)
    return ", ".join(map(str, items[:limit])) + (f" 외 {len(items) - limit}개" if len(items) > limit else "")


def _export_media_minutes(export) -> Counter:
    """내보내기의 사진·동영상 줄을 (날짜, 시, 분)별 개수로 센다."""
    counts: Counter = Counter()
    for iso, day in export.days.items():
        for m in day.messages:
            if m.sender is None:
                continue
            first = m.lines[0]
            hit = _PHOTO.match(first)
            n = (int(hit[1]) if hit and hit[1] else 1) if hit else (1 if first == "동영상" else 0)
            if n:
                hour, minute = clock_to_hm(m.clock)
                counts[datetime.fromisoformat(iso).replace(hour=hour, minute=minute)] += n
    return counts


def _match_media(want: Counter, have: Counter) -> tuple[list[datetime], list[datetime]]:
    """내보내기의 분별 개수와 받은 미디어의 분별 개수를 맞춘다. (받지 못한 줄, 내보내기에 없는 미디어)를 돌려준다."""
    have = Counter(have)
    missing: list[datetime] = []
    for when in sorted(want):
        for _ in range(want[when]):
            for slack in MEDIA_SLACK:
                key = datetime.fromtimestamp(when.timestamp() + slack * 60)
                if have[key] > 0:
                    have[key] -= 1
                    break
            else:
                missing.append(when)
    return missing, sorted(k for k, n in have.items() for _ in range(n))


def _file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def verify_room(directory: Path, rehash: bool = False) -> RoomResult:
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    result = RoomResult(manifest["id"], manifest["title"])
    export = load_existing(directory)

    if export.message_count != manifest.get("messageCount"):
        result.suspect(f"메시지 수가 매니페스트({manifest.get('messageCount')})와 다름: 파일 {export.message_count}")
    if not export.message_count:
        result.undecidable("저장된 메시지 없음")

    index_path = directory / "attachments.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    stored = {"files": index.get("files", {}), "media": index.get("media", {})}

    # 받은 파일 자체: 있는지, 크기·해시가 기록과 같은지, 서버가 목록과 다른 크기를 준 항목
    for kind, records in stored.items():
        gone, bad_size, bad_hash, server_diff = [], [], [], []
        for item_id, rec in records.items():
            path = directory / kind / rec["name"]
            if not path.is_file():
                gone.append(rec["name"])
            elif path.stat().st_size != rec["size"]:
                bad_size.append(rec["name"])
            elif rehash and _file_hash(path) != rec["sha256"]:
                bad_hash.append(rec["name"])
            if "expectedSize" in rec:
                server_diff.append(rec["name"])
        for label, names in (("파일 없음", gone), ("크기가 기록과 다름", bad_size), ("해시가 기록과 다름", bad_hash)):
            if names:
                result.suspect(f"{kind}/ {label} {len(names)}개: {_sample(names)}")
        if server_diff:
            result.suspect(f"{kind}/ 서버가 목록과 다른 크기의 파일을 준 항목 {len(server_diff)}개(원본이 아닐 수 있음): {_sample(server_diff)}")

    want_files = export.attachment_names
    want_media = _export_media_minutes(export)
    if manifest["id"].startswith("pc-"):
        if want_files or want_media:
            result.undecidable("클라우드에 매칭되지 않은 방이라 내보내기의 첨부·사진을 대조할 수 없음")
        return result
    if not index_path.exists():
        if want_files or want_media:
            result.undecidable("받은 첨부 기록이 없어 내보내기의 첨부·사진을 대조할 수 없음(download 전이거나 클라우드에 없음)")
        return result

    span = export.date_range
    in_span = (lambda when: span[0] <= when.date().isoformat() <= span[1]) if span else (lambda when: False)

    # 파일: 내보내기의 '파일: 이름'과 받은 파일의 원래 이름
    have_names = {_STORED_NAME.sub("", rec["name"]) for rec in stored["files"].values()}
    wanted = {"".join(split_original(n)): n for n in want_files}
    only_export = [orig for key, orig in wanted.items() if key not in have_names]
    only_cloud = [rec for rec in stored["files"].values()
                  if _STORED_NAME.sub("", rec["name"]) not in wanted]
    if only_export:
        result.suspect(f"내보내기에만 있고 클라우드에서 받지 못한 파일 {len(only_export)}개: {_sample(only_export)} (톡클라우드에 백업한 뒤 다시 받아도 남으면 보관 기간 만료로 복구할 수 없다)")
    outside = [r for r in only_cloud if not in_span(datetime.fromtimestamp(int(r["createdAt"]) / 1000))]
    inside = [r["name"] for r in only_cloud if r not in outside]
    if inside:
        result.suspect(f"클라우드에만 있고 내보내기(기간 안)에 없는 파일 {len(inside)}개: {_sample(inside)}")
    if outside:
        result.notes.append(f"클라우드에만 있는 파일 {len(outside)}개는 내보내기 기간({span[0] if span else '-'}~{span[1] if span else '-'}) 밖이라 참고만 함")

    # 사진·동영상: 줄에 파일명이 없어 시각(분)으로 맞춘다
    have_media = Counter(datetime.fromtimestamp(int(rec["createdAt"]) / 1000).replace(second=0, microsecond=0) for rec in stored["media"].values())
    missing, extra = _match_media(want_media, have_media)
    if missing:
        result.suspect(f"내보내기의 사진·동영상 {len(missing)}개에 맞는 받은 파일이 없음: {_sample(f'{m:%Y-%m-%d %H:%M}' for m in missing)}")
    extra_in = [e for e in extra if in_span(e)]
    if extra_in:
        result.suspect(f"클라우드에만 있고 내보내기(기간 안)에 없는 사진·동영상 {len(extra_in)}개: {_sample(f'{e:%Y-%m-%d %H:%M}' for e in extra_in)}")
    if len(extra) > len(extra_in):
        result.notes.append(f"클라우드에만 있는 사진·동영상 {len(extra) - len(extra_in)}개는 내보내기 기간 밖이라 참고만 함")
    return result


def verify_archive(root: Path, rehash: bool = False) -> list[RoomResult]:
    return [verify_room(m.parent, rehash) for m in sorted(root.glob("*/manifest.json"))]


def markdown(results: list[RoomResult], rehash: bool) -> str:
    count = Counter(r.status for r in results)
    out = [f"# 검증 보고서 ({datetime.now():%Y-%m-%d %H:%M})", "",
           f"- 방 {len(results)}개: 일치 {count[OK]}, 의심 {count[SUSPECT]}, 판정 불가 {count[UNDECIDABLE]}",
           f"- 받은 파일 확인: 있음·크기 대조{'·SHA-256 재계산' if rehash else '(SHA-256 재계산은 --hash)'}",
           "- 확인하지 못한 것: 내보내기가 PC에 저장된 대화 전부인지(카카오톡 화면에서만 확인 가능), 사진·동영상 대조는 시각(분) 근사"]
    for status in (SUSPECT, UNDECIDABLE):
        rows = [r for r in results if r.status == status]
        if rows:
            out += ["", f"## {status} ({len(rows)}개 방)"]
            for r in rows:
                out.append(f"- **{r.title}** ({r.id})")
                out += [f"  - {x}" for x in (*r.suspects, *r.notes)]
    return "\n".join(out) + "\n"
