"""톡클라우드 정리: 로컬에 검증된 항목만 방 단위로 휴지통으로 옮긴다(영구 삭제 없음).

기본은 dry-run이다. 후보를 계산해 계획 파일과 승인 토큰을 보여 줄 뿐 톡클라우드에는 접속하지 않는다.
사용자가 같은 조건에 `--approve <토큰>`을 주면 서버의 현재 항목과 한 번 더 대조한 뒤 `POST /trashcan`으로 옮긴다.
삭제한 항목은 방의 attachments.json 기록에 `trashedAt`을 남기고, 로컬 파일은 그대로 둔다.
"""
from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .cloud import API, JS_GET, AuthError, CloudError, fetch_chat_lists, find_dicts, list_items, open_session
from .config import Policy
from .download import VERTICALS, load_index, save_index
from .jsonio import write_json
from .verify import file_hash

TRASH_URL = f"{API}/trashcan"
BATCH = 20  # 한 요청에 보내는 항목 수(서버 한도는 100)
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
        key = self.room_id + "|" + "|".join(sorted(f"{c.kind}:{c.id}:{c.sha256}" for c in self.candidates))
        return hashlib.sha256(key.encode()).hexdigest()[:12]


def find_room_dir(root: Path, room_id: str) -> Path:
    found = [d for d in root.glob(f"{room_id}_*") if d.is_dir()]
    if len(found) != 1:
        raise CleanupError(f"방 폴더를 하나로 정하지 못했습니다: {room_id} ({len(found)}개)")
    return found[0]


def build_plan(directory: Path, room_id: str, kinds: tuple[str, ...], limit: int = 0) -> Plan:
    """attachments.json의 항목 중 파일이 있고 크기·SHA-256이 기록과 같은 것만 후보로 삼는다. 해시는 지금 다시 계산한다."""
    index = load_index(directory)
    plan = Plan(room_id, [])
    for kind in kinds:
        folder = directory / VERTICALS[kind]
        for item_id, rec in sorted(index[VERTICALS[kind]].items(), key=lambda kv: kv[1]["createdAt"]):
            path = folder / rec["name"]
            if "trashedAt" in rec:
                continue
            if "expectedSize" in rec:
                plan.skipped.append(f"{rec['name']}: 서버 목록 크기와 달랐던 항목")
            elif not path.exists():
                plan.skipped.append(f"{rec['name']}: 로컬 파일 없음")
            elif path.stat().st_size != rec["size"]:
                plan.skipped.append(f"{rec['name']}: 로컬 크기가 기록과 다름")
            elif file_hash(path) != rec["sha256"]:
                plan.skipped.append(f"{rec['name']}: 로컬 SHA-256이 기록과 다름")
            else:
                plan.candidates.append(Candidate(kind, item_id, rec["name"], rec["size"], rec["sha256"]))
    if limit:
        plan.candidates = plan.candidates[:limit]
    return plan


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


async def trash_candidates(page, plan: Plan, log=print, pause: float = 1.0) -> list[Candidate]:
    """서버의 현재 항목과 대조해 모두 일치할 때만 휴지통으로 옮기고, 옮긴 뒤 서버 목록에서 사라졌는지 확인한다."""
    by_kind: dict[str, dict[str, dict]] = {}
    for kind in {c.kind for c in plan.candidates}:
        by_kind[kind] = await _server_items(page, kind, plan.room_id, 300)
    for c in plan.candidates:
        server = by_kind[c.kind].get(c.id)
        if server is None or int(server["size"] or -1) != c.size:
            raise CleanupError(f"서버의 항목과 달라 아무것도 삭제하지 않고 멈춥니다: {c.name}")
    done: list[Candidate] = []
    for start in range(0, len(plan.candidates), BATCH):
        batch = plan.candidates[start:start + BATCH]
        res = await page.evaluate(JS_TRASH, [TRASH_URL, trash_body(batch)])
        if res["status"] in (401, 403):
            raise AuthError("톡클라우드 로그인이 풀렸습니다. 결과를 확인한 뒤 다시 실행하세요")
        if not 200 <= res["status"] < 300:
            raise CleanupError(f"휴지통 이동 실패(HTTP {res['status']}). 재시도하지 않고 멈춥니다. 서버 목록으로 결과를 확인하세요")
        done += batch
        log(f"  휴지통으로 이동 {len(done)}/{len(plan.candidates)}")
        await asyncio.sleep(pause)
    for kind in by_kind:
        remaining = await _server_items(page, kind, plan.room_id, 300)
        left = [c.name for c in done if c.kind == kind and c.id in remaining]
        if left:
            raise CleanupError(f"요청은 받아들여졌지만 서버 목록에 남아 있습니다: {', '.join(left[:5])}")
    return done


def mark_trashed(directory: Path, done: list[Candidate]) -> None:
    index = load_index(directory)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    for c in done:
        index[VERTICALS[c.kind]][c.id]["trashedAt"] = now
    save_index(directory, index)


async def run_cleanup(profile: Path, root: Path, room_id: str, policy: Policy, kinds: tuple[str, ...], limit: int,
                      approve: str | None, headed: bool = False, log=print) -> Plan:
    if room_id not in policy.cleanup_allow:
        raise CleanupError(f"설정의 [cleanup] allow에 없는 방입니다: {room_id}")
    directory = find_room_dir(root, room_id)
    plan = build_plan(directory, room_id, kinds, limit)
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
    if approve != plan.token:
        raise CleanupError("승인 토큰이 현재 후보와 맞지 않습니다. dry-run을 다시 실행해 토큰을 확인하세요")
    async with open_session(profile, headed, log) as (_, page):
        done = await trash_candidates(page, plan, log)
    mark_trashed(directory, done)
    log(f"휴지통으로 이동 완료: {len(done)}개. 로컬 파일은 그대로 있습니다")
    return plan
