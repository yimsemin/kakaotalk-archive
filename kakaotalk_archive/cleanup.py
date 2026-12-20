"""톡클라우드 정리: 로컬에 검증된 항목만 휴지통으로 옮긴다(영구 삭제 없음). 대상은 방 하나 또는 목록 CSV다.

후보 제안(suggest)은 첨부 기록만 읽어 방별 용량을 합산하고, 목록 CSV의 초안을 만든다.

기본은 dry-run이다. 후보를 계산해 계획 파일과 승인 토큰을 보여 줄 뿐 톡클라우드에는 접속하지 않는다.
사용자가 같은 조건에 `--approve <토큰>`을 주면 서버의 현재 항목과 한 번 더 대조한 뒤 `POST /trashcan`으로 옮긴다.
삭제한 항목은 방의 attachments.json 기록에 `trashedAt`을 남기고, 로컬 파일은 그대로 둔다.
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TextIO

from .clock import now_iso
from .cloud import API, AuthError, CloudError, fetch_chat_lists, find_dicts, list_items, open_session
from .config import Policy
from .download import VERTICALS
from .jsonio import write_json
from .store import load_index, save_index
from .verify import file_hash

TRASH_URL = f"{API}/trashcan"
BATCH = 20  # 한 요청에 보내는 항목 수(서버 한도는 100)
LIST_COLUMNS = ("방 ID", "백업 파일명")  # 목록 CSV에서 읽는 열
SUGGEST_COLUMNS = (*LIST_COLUMNS, "대화방", "종류", "MB", "올린 날짜")  # 후보 목록 CSV의 열
CSV_TEXT_PREFIX = "\t"  # 인용된 셀의 텍스트를 Excel에서 수식이나 숫자로 해석하지 않게 한다.
KIND_LABELS = {"FILE": "파일", "MEDIA": "사진·동영상"}
CLEANUP_KINDS = {"files": ("FILE",), "media": ("MEDIA",), "all": ("FILE", "MEDIA")}
CANDIDATES_CHANGED = "승인 토큰이 현재 후보와 맞지 않습니다. 후보를 다시 확인하고 승인하세요"
# 페이지 안에서 실행한다. 성공(2xx) 여부만 돌려준다.
JS_TRASH = """async ([url, body]) => {
  const r = await fetch(url, {method: 'POST', credentials: 'include', redirect: 'error',
    headers: {Accept: 'application/json+javascript', 'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  return {status: r.status};
}"""


class CleanupError(CloudError):
    """정리를 시작하지 않거나 중간에 멈춰야 할 때(허용 목록 밖, 토큰 불일치, 서버와 다른 항목)."""


@dataclass(frozen=True)
class Candidate:
    kind: str  # 톡클라우드 종류: FILE·MEDIA
    id: str
    name: str
    size: int
    sha256: str


@dataclass
class Plan:
    room_id: str
    candidates: list[Candidate]
    skipped: list[str] = field(default_factory=list)  # 로컬 검증을 통과하지 못해 후보에서 뺀 항목과 이유

    @property
    def token(self) -> str:
        """같은 방·같은 후보 목록일 때만 같은 값이다. 후보가 바뀌면 이전 승인은 무효다."""
        rows = sorted((c.kind, c.id, c.name, c.size, c.sha256) for c in self.candidates)
        key = json.dumps([self.room_id, rows])
        return hashlib.sha256(key.encode()).hexdigest()[:12]


def find_room_dir(root: Path, room_id: str) -> Path:
    found = [d for d in root.glob(f"{room_id}_*") if d.is_dir()]
    if len(found) != 1:
        raise CleanupError(f"방 폴더를 하나로 정하지 못했습니다: {room_id} ({len(found)}개)")
    return found[0]


def local_problem(path: Path, rec: dict) -> str:
    """해시를 계산하지 않고 알 수 있는, 후보에서 빼야 하는 이유. 없으면 빈 문자열."""
    if "expectedSize" in rec:
        return "서버 목록 크기와 달랐던 항목"
    if not path.exists():
        return "이 PC에 파일 없음"
    if path.stat().st_size != rec["size"]:
        return "파일 크기가 기록과 다름"
    return ""


def matches(rec: dict, older_than: datetime | None, min_bytes: int) -> bool:
    """후보 조건(이 날짜보다 먼저 올라왔고, 이 크기 이상)에 맞는가. 후보 찾기와 휴지통 이동이 같은 기준을 쓴다."""
    return rec["size"] >= min_bytes and (older_than is None or datetime.fromtimestamp(int(rec["createdAt"]) / 1000) < older_than)


def build_plan(directory: Path, room_id: str, kinds: tuple[str, ...], limit: int = 0, names: set[str] | None = None,
               older_than: datetime | None = None, min_bytes: int = 0) -> Plan:
    """attachments.json의 항목 중 파일이 있고 크기·SHA-256이 기록과 같은 것만 후보로 삼는다. 해시는 지금 다시 계산한다.

    names를 주면 그 파일명의 항목만 보고, 기록에서 찾지 못한 이름과 이미 옮긴 이름은 skipped에 남긴다."""
    index = load_index(directory)
    plan = Plan(room_id, [])
    unseen = set(names or ())
    for kind in kinds:
        folder = directory / VERTICALS[kind]
        for item_id, rec in sorted(index[VERTICALS[kind]].items(), key=lambda kv: kv[1]["createdAt"]):
            if not matches(rec, older_than, min_bytes):
                continue
            path = folder / rec["name"]
            if names is not None:
                if rec["name"] not in names:
                    continue
                unseen.discard(rec["name"])
            if "trashedAt" in rec:
                if names is not None:
                    plan.skipped.append(f"{rec['name']}: 이미 휴지통으로 옮긴 항목")
                continue
            if problem := local_problem(path, rec):
                plan.skipped.append(f"{rec['name']}: {problem}")
            elif file_hash(path) != rec["sha256"]:
                plan.skipped.append(f"{rec['name']}: SHA-256이 기록과 다름")
            else:
                plan.candidates.append(Candidate(kind, item_id, rec["name"], rec["size"], rec["sha256"]))
    plan.skipped += [f"{name}: 첨부 기록에 없음" for name in sorted(unseen)]
    if limit:
        plan.candidates = plan.candidates[:limit]
    return plan


@dataclass(frozen=True)
class Suggestion:
    room_id: str
    room: str  # 방 폴더 이름의 제목
    kind: str
    name: str
    size: int
    created: datetime


def suggest(root: Path, kinds: tuple[str, ...], room_ids: set[str] | None = None, older_than: datetime | None = None,
            min_bytes: int = 0) -> list[Suggestion]:
    """첨부 기록에서 아직 옮기지 않았고 로컬 파일의 크기가 맞는 항목을 큰 순서로 돌려준다.

    SHA-256은 여기서 계산하지 않는다(전체를 읽으면 오래 걸린다). 옮기기 전의 cleanup이 다시 계산한다."""
    if room_ids:
        directories = [find_room_dir(root, room_id) for room_id in sorted(room_ids)]
    else:
        directories = sorted(d for d in root.glob("*_*") if d.is_dir())
    found: list[Suggestion] = []
    for directory in directories:
        room_id, _, title = directory.name.partition("_")
        if not room_id:  # _inbox 같은 방이 아닌 폴더
            continue
        index = load_index(directory)
        for kind in kinds:
            for rec in index[VERTICALS[kind]].values():
                if "trashedAt" in rec or not matches(rec, older_than, min_bytes):
                    continue
                if not local_problem(directory / VERTICALS[kind] / rec["name"], rec):
                    created = datetime.fromtimestamp(int(rec["createdAt"]) / 1000)
                    found.append(Suggestion(room_id, title, kind, rec["name"], rec["size"], created))
    return sorted(found, key=lambda s: (-s.size, s.room_id, s.name))


def room_totals(items: list[Suggestion]) -> list[tuple[str, str, int, int]]:
    """(방 ID, 제목, 개수, 바이트)를 용량이 큰 순서로."""
    totals: dict[str, list] = {}
    for s in items:
        row = totals.setdefault(s.room_id, [s.room_id, s.room, 0, 0])
        row[2] += 1
        row[3] += s.size
    return sorted((tuple(r) for r in totals.values()), key=lambda r: (-r[3], r[0]))


def write_list(path: Path, items: list[Suggestion]) -> None:
    """cleanup --list가 읽는 CSV를 새로 만든다. 사용자가 고친 목록을 덮어쓰지 않도록 이미 있는 파일은 거절한다."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "x", encoding="utf-8-sig", newline="") as fh:  # BOM: 엑셀에서 한글이 깨지지 않게
            write_suggestions(fh, items)
    except FileExistsError as exc:
        raise CleanupError(f"이미 있는 파일이라 덮어쓰지 않습니다. 다른 이름을 지정하세요: {path}") from exc
    except OSError as exc:
        raise CleanupError(f"목록을 쓰지 못했습니다: {path} ({exc})") from exc


def write_suggestions(output: TextIO, items: list[Suggestion]) -> None:
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(SUGGEST_COLUMNS)
    for item in items:
        text_cells = (CSV_TEXT_PREFIX + value for value in (item.room_id, item.name, item.room))
        writer.writerow((*text_cells, KIND_LABELS[item.kind], f"{item.size / 1e6:.2f}", f"{item.created:%Y-%m-%d}"))


def read_list(path: Path) -> dict[str, set[str]]:
    """목록 CSV를 {방 ID: 파일명 집합}으로 읽는다."""
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if not set(LIST_COLUMNS) <= set(reader.fieldnames or ()):
                raise CleanupError(f"목록에 필요한 열이 없습니다: {', '.join(LIST_COLUMNS)}")
            targets: dict[str, set[str]] = {}
            for row in reader:
                cells = (row[column] or "" for column in LIST_COLUMNS)
                room_id, name = (cell.removeprefix(CSV_TEXT_PREFIX) if cell.startswith(CSV_TEXT_PREFIX) else cell.strip()
                                 for cell in cells)
                if not room_id.strip() or not name.strip():
                    raise CleanupError(f"목록 {reader.line_num}번째 줄에 빈 값이 있습니다")
                targets.setdefault(room_id, set()).add(name)
    except (OSError, UnicodeError) as exc:
        raise CleanupError(f"목록을 읽지 못했습니다: {path} ({exc})") from exc
    return targets


def trash_body(batch: list[Candidate]) -> dict:
    return {"trashContents": [{"id": c.id, "source": "TALK", "type": "FILE"} for c in batch]}


async def _server_items(page, kind: str, room_id: str, pause_ms: int) -> dict[str, dict]:
    chats = {r["hashedChatId"]: r for r in find_dicts((await fetch_chat_lists(page))[kind], "hashedChatId")}
    if room_id not in chats:
        return {}
    res = await list_items(page, kind, chats[room_id], pause_ms)
    if res["status"] != 200:
        raise CleanupError(f"{kind} 목록 조회 실패(HTTP {res['status']}). 삭제하지 않고 멈춥니다")
    return {i["id"]: i for i in res["items"]}


async def trash_candidates(page, plan: Plan, log=print, pause: float = 1.0, skip_mismatch: bool = False,
                           on_done=None, before_move=None) -> list[Candidate]:
    """서버의 현재 항목과 대조해 일치하는 것만 휴지통으로 옮기고, 옮긴 뒤 서버 목록에서 사라졌는지 확인한다.

    서버와 다른 항목이 있으면 아무것도 옮기지 않고 멈추며, skip_mismatch면 그 항목만 빼고 옮긴다.
    on_done은 서버 목록에서 사라진 것을 확인한 항목을 받는다(중간에 실패해 멈출 때도 그때까지의 항목으로 부른다).
    before_move는 서버 목록을 읽은 뒤 첫 이동 요청 전에 승인 범위를 다시 확인한다."""
    by_kind: dict[str, dict[str, dict]] = {}
    for kind in {c.kind for c in plan.candidates}:
        by_kind[kind] = await _server_items(page, kind, plan.room_id, 300)
    matched: list[Candidate] = []
    for c in plan.candidates:
        server = by_kind[c.kind].get(c.id)
        if server is not None and int(server["size"] or -1) == c.size:
            matched.append(c)
        elif skip_mismatch:
            log(f"  서버에 없거나 크기가 달라 건너뜀: {c.name}")
        else:
            raise CleanupError(f"서버의 항목과 달라 아무것도 삭제하지 않고 멈춥니다: {c.name}")
    done: list[Candidate] = []
    left: list[str] = []
    if matched and before_move:
        await before_move()
    try:
        for start in range(0, len(matched), BATCH):
            batch = matched[start:start + BATCH]
            res = await page.evaluate(JS_TRASH, [TRASH_URL, trash_body(batch)])
            if res["status"] in (401, 403):
                raise AuthError("톡클라우드 로그인이 풀렸습니다. 결과를 확인한 뒤 다시 실행하세요")
            if not 200 <= res["status"] < 300:
                raise CleanupError(f"휴지통 이동 실패(HTTP {res['status']}). 재시도하지 않고 멈춥니다. 서버 목록으로 결과를 확인하세요")
            done += batch
            log(f"  휴지통으로 이동 {len(done)}/{len(matched)}")
            await asyncio.sleep(pause)
    finally:
        if done:
            remaining = {kind: await _server_items(page, kind, plan.room_id, 300) for kind in {c.kind for c in done}}
            left = [c.name for c in done if c.id in remaining[c.kind]]
            done = [c for c in done if c.id not in remaining[c.kind]]
            if on_done:
                on_done(done)
    if left:
        raise CleanupError(f"요청은 받아들여졌지만 서버 목록에 남아 있습니다: {', '.join(left[:5])}")
    return done


def mark_trashed(directory: Path, done: list[Candidate]) -> None:
    index = load_index(directory)
    now = now_iso()
    for c in done:
        index[VERTICALS[c.kind]][c.id]["trashedAt"] = now
    save_index(directory, index)


def prepare_cleanup(root: Path, room_id: str, policy: Policy, kinds: tuple[str, ...], limit: int,
                    older_than: datetime | None = None, min_bytes: int = 0) -> tuple[Path, Plan]:
    if room_id not in policy.cleanup_allow:
        raise CleanupError(f"설정의 [cleanup] allow에 없는 방입니다: {room_id}")
    directory = find_room_dir(root, room_id)
    return directory, build_plan(directory, room_id, kinds, limit, older_than=older_than, min_bytes=min_bytes)


async def run_cleanup(profile: Path, root: Path, room_id: str, policy: Policy, kinds: tuple[str, ...], limit: int,
                      approve: str | None, headed: bool = False, log=print, older_than: datetime | None = None,
                      min_bytes: int = 0) -> Plan:
    directory, plan = prepare_cleanup(root, room_id, policy, kinds, limit, older_than, min_bytes)
    if approve is not None and approve != plan.token:
        raise CleanupError(CANDIDATES_CHANGED)
    write_json(root / "cleanup_plan.json", {
        "room": room_id, "token": plan.token,
        "candidates": [c.__dict__ for c in plan.candidates], "skipped": plan.skipped,
    })
    log(f"삭제 후보 {len(plan.candidates)}개 ({sum(c.size for c in plan.candidates) / 1e6:.1f} MB), 후보에서 뺀 항목 {len(plan.skipped)}개")
    if not plan.candidates:
        return plan
    if approve is None:
        log(f"승인 토큰: {plan.token}  (계획: {root / 'cleanup_plan.json'}). 톡클라우드에는 접속하지 않았습니다")
        return plan

    async def recheck() -> None:
        current = await asyncio.to_thread(build_plan, directory, room_id, kinds, limit, None, older_than, min_bytes)
        if approve != current.token:
            raise CleanupError(CANDIDATES_CHANGED)

    async with open_session(profile, headed, log) as (_, page):
        done = await trash_candidates(page, plan, log, on_done=lambda d: mark_trashed(directory, d), before_move=recheck)
    log(f"휴지통으로 이동 완료: {len(done)}개. 이 PC의 백업 파일은 그대로 있습니다")
    return plan


def outside_message(root: Path, targets: dict[str, set[str]], outside: list[str], policy: Policy) -> str:
    """allow에 없는 방을 모두(방 이름·파일 수 병기) 보여 주고, 허용하려면 allow에 넣을 줄을 함께 안내한다."""
    def title(room_id: str) -> str:
        found = [d.name[len(room_id) + 1:] for d in root.glob(f"{room_id}_*") if d.is_dir()]
        return found[0] if len(found) == 1 else ""

    lines = [f"설정의 [cleanup] allow에 없는 방이 목록에 있습니다({len(outside)}개, 목록 전체 {len(targets)}개 중 허용 {len(targets) - len(outside)}개):"]
    lines += [f"  {room_id}  파일 {len(targets[room_id])}개  {title(room_id)}" for room_id in outside]
    keep = sorted(set(policy.cleanup_allow))
    lines.append("허용하려면 config.local.toml의 [cleanup] allow에 방 ID를 넣으세요(허용하지 않을 방은 목록 CSV에서 줄을 지워도 됩니다). 지금 허용: " + (", ".join(keep) or "없음"))
    return "\n".join(lines)


async def run_cleanup_list(profile: Path, root: Path, list_path: Path, policy: Policy, kinds: tuple[str, ...], limit: int,
                           approve: str | None, headed: bool = False, log=print) -> list[Plan]:
    """목록 CSV의 항목만 방마다 옮긴다. 승인 토큰 하나가 모든 방의 후보를 덮고, 서버와 다른 항목은 건너뛴다."""
    targets = read_list(list_path)
    outside = sorted(set(targets) - set(policy.cleanup_allow))
    if outside:
        raise CleanupError(outside_message(root, targets, outside, policy))
    directories = {room_id: find_room_dir(root, room_id) for room_id in sorted(targets)}
    log(f"목록의 방 {len(targets)}개, 파일 {sum(map(len, targets.values()))}개의 이 PC의 백업 파일을 확인합니다")
    plans: list[Plan] = []
    count = 0
    for room_id, directory in directories.items():
        plan = build_plan(directory, room_id, kinds, names=targets[room_id])
        if limit:
            plan.candidates = plan.candidates[:limit - count]
        count += len(plan.candidates)
        plans.append(plan)
    token = hashlib.sha256("|".join(p.token for p in plans).encode()).hexdigest()[:12]
    write_json(root / "cleanup_plan.json", {"token": token, "rooms": [
        {"room": p.room_id, "candidates": [c.__dict__ for c in p.candidates], "skipped": p.skipped} for p in plans
    ]})
    size = sum(c.size for p in plans for c in p.candidates)
    active = [p for p in plans if p.candidates]
    log(f"삭제 후보 {count}개 ({size / 1e9:.2f} GB, 방 {len(active)}개), 후보에서 뺀 항목 {sum(len(p.skipped) for p in plans)}개")
    if not count:
        return plans
    if approve is None:
        log(f"승인 토큰: {token}  (계획: {root / 'cleanup_plan.json'}). 톡클라우드에는 접속하지 않았습니다")
        return plans
    if approve != token:
        raise CleanupError("승인 토큰이 현재 후보와 맞지 않습니다. dry-run을 다시 실행해 토큰을 확인하세요")
    moved = 0
    async with open_session(profile, headed, log) as (_, page):
        for number, plan in enumerate(active, 1):
            directory = directories[plan.room_id]
            log(f"방 {number}/{len(active)}: {directory.name} ({len(plan.candidates)}개)")
            done = await trash_candidates(page, plan, log, skip_mismatch=True,
                                          on_done=lambda d, directory=directory: mark_trashed(directory, d))
            moved += len(done)
    log(f"휴지통으로 이동 완료: {moved}개, 건너뜀 {count - moved}개. 이 PC의 백업 파일은 그대로 있습니다")
    return plans
