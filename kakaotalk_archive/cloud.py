"""톡클라우드 웹 세션: 로그인 확인, 방 목록·항목 조회, 방 목록·첨부 파일명 스냅샷 JSON 저장.

drawer-api는 `Accept: application/json+javascript` 헤더와 로그인 쿠키가 있어야 응답한다(없으면 403).
전용 프로필(.browser-profile)의 Chrome에서 사용자가 직접 로그인하고, 요청은 톡클라우드 페이지 안에서 보낸다.
쿠키는 파일로 내보내지 않는다. 파일 받기는 download.py가 이 모듈의 세션을 쓴다.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

from .jsonio import write_text

BASE = "https://talkcloud.kakao.com"
API = "https://drawer-api.kakao.com"
PAGE_SIZE = 100
KINDS = ("FILE", "MEDIA")  # 톡클라우드의 verticalType: 파일(첨부), 미디어(사진·동영상)

# 페이지 안에서 실행한다.
JS_GET = """async (url) => {
  const r = await fetch(url, {credentials: 'include', headers: {Accept: 'application/json+javascript'}});
  return {status: r.status, body: r.ok ? await r.json() : null};
}"""
# 방의 항목 목록. offset=마지막 항목의 drawerId로 이어 읽는다(hasMore가 false가 될 때까지).
# known(이미 받은 항목 ID)이 있으면 최신순 조회에서 새 항목이 없는 페이지가 나올 때 멈춘다.
JS_ITEMS = """async ([api, vertical, chatId, joined, size, pauseMs, direction, known]) => {
  const have = known ? new Set(known) : null;
  const out = []; let offset = null;
  for (let page = 0; page < 5000; page++) {
    if (page > 0) await new Promise(r => setTimeout(r, pauseMs));
    const q = new URLSearchParams({verticalType: vertical, fetchCount: String(size), joined: String(joined), direction, chatId});
    if (offset !== null) q.set('offset', offset);
    const r = await fetch(api + '/v2/mediaFile/list?' + q, {credentials: 'include', headers: {Accept: 'application/json+javascript'}});
    if (!r.ok) return {status: r.status, items: out};
    const j = await r.json();
    out.push(...j.items.map(i => ({id: String(i.id), createdAt: i.createdAt, originalFileName: i.originalFileName || null,
      extension: i.extension || null, size: i.size, url: i.url, contentType: i.contentType, mimeType: i.mimeType || null})));
    if (!j.hasMore || !j.items.length) return {status: 200, items: out};
    if (have && !j.items.some(i => !have.has(String(i.id)))) return {status: 200, items: out};
    const next = String(j.items[j.items.length - 1].drawerId);
    if (next === offset) return {status: -1, items: out};
    offset = next;
  }
  return {status: -2, items: out};
}"""


class CloudError(RuntimeError):
    """톡클라우드 조회를 이어갈 수 없을 때(로그인 풀림, 목록 조회 실패)."""


class AuthError(CloudError):
    """401/403: 로그인이 풀렸다. 재시도하지 않고 멈춘다."""


@asynccontextmanager
async def open_session(profile: Path, headed: bool = False, log=print):
    """전용 프로필의 Chrome으로 톡클라우드에 접속해 로그인될 때까지 기다린 뒤 (ctx, page)를 준다. 로그인이 안 되면 AuthError."""
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(str(profile), channel="chrome", headless=not headed)
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto(f"{BASE}/file")
            if headed:
                log("열린 Chrome 창에서 톡클라우드에 로그인하세요(로그인되어 있으면 그대로 기다리면 됩니다). 최대 5분 대기.")
            loop = asyncio.get_running_loop()
            deadline = loop.time() + (300 if headed else 15)
            while True:
                try:
                    if page.url.startswith(BASE) and (await page.evaluate(JS_GET, f"{API}/user/info"))["status"] == 200:
                        break
                except Exception:  # 로그인 화면으로 이동하는 중
                    pass
                if loop.time() > deadline:
                    raise AuthError("톡클라우드에 로그인되어 있지 않습니다. 다시 실행해 열린 Chrome 창에서 로그인하세요(명령줄은 --headed)")
                await asyncio.sleep(2)
            yield ctx, page
        finally:
            await ctx.close()


@asynccontextmanager
async def session_scope(session, profile: Path, headed: bool = False, log=print):
    """이미 열린 세션(ctx, page)이 있으면 그것을 쓰고 닫지 않는다. 없으면 새로 열어 쓰고 닫는다."""
    if session is not None:
        yield session
        return
    async with open_session(profile, headed, log) as opened:
        yield opened


async def fetch_chat_lists(page) -> dict[str, dict]:
    """종류(FILE·MEDIA)별 방 목록 응답."""
    lists = {}
    for kind in KINDS:
        res = await page.evaluate(JS_GET, f"{API}/chat/list?verticalType={kind}")
        if res["status"] != 200:
            raise CloudError(f"방 목록({kind}) 조회 실패: HTTP {res['status']}")
        lists[kind] = res["body"]
    return lists


async def list_items(page, kind: str, chat: dict, pause_ms: int, direction: str = "ASC", known: list[str] | None = None) -> dict:
    """방(chat: 방 목록의 항목)의 항목을 모두 읽는다. {status, items}. status가 200이 아니면 중간까지 읽은 items만 있다."""
    return await page.evaluate(JS_ITEMS, [API, kind, chat["chatId"], chat.get("joined") is not False, PAGE_SIZE, pause_ms, direction, known])


def find_dicts(node, key: str) -> list[dict]:
    """응답 JSON 어디에 있든 key를 가진 dict 목록을 모은다(응답의 목록 필드 이름에 기대지 않기 위해)."""
    found: list[dict] = []
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if key in cur:
                found.append(cur)
            else:
                stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return found


def parse_rooms(payloads: list[dict]) -> dict[str, dict]:
    rooms: dict[str, dict] = {}
    for payload in payloads:
        for r in find_dicts(payload, "hashedChatId"):
            rooms[r["hashedChatId"]] = {"title": r.get("title", ""), "chatType": r.get("chatType", ""), "count": r.get("count", 0)}
    return rooms


async def collect_snapshot(profile: Path, out: Path, limit: int | None = None, log=print, headed: bool = False, session=None) -> dict:
    async with session_scope(session, profile, headed, log) as (_, page):
        payloads = list((await fetch_chat_lists(page)).values())
        rooms = parse_rooms(payloads)
        chats = {r["hashedChatId"]: r for r in find_dicts(payloads[0], "hashedChatId")}  # 파일 목록이 있는 방
        file_rooms = list(chats)[:limit] if limit else list(chats)
        log(f"방 {len(rooms)}개, 파일 목록이 있는 방 {len(chats)}개")
        names: dict[str, list[str]] = {}
        for n, rid in enumerate(file_rooms, 1):
            res = await list_items(page, "FILE", chats[rid], 300)
            if res["status"] != 200:
                raise CloudError(f"파일 목록 조회 실패(HTTP {res['status']}), {n}번째 방에서 중단")
            names[rid] = sorted({i["originalFileName"] for i in res["items"] if i["originalFileName"]})
            await asyncio.sleep(0.5)  # 방 사이 대기(서버 부담을 줄인다)
            if n % 20 == 0:
                log(f"  파일 방 {n}/{len(file_rooms)}")

    snapshot = {
        "rooms": [
            {"hashedChatId": rid, "title": r["title"], "chatType": r["chatType"], "files": names.get(rid, [])}
            for rid, r in rooms.items()
        ],
        "complete": limit is None,  # False면 일부 방의 파일명을 모으지 않은 시험용 스냅샷
    }
    write_text(out, json.dumps(snapshot, ensure_ascii=False))
    return snapshot
