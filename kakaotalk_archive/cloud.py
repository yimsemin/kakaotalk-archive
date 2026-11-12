"""톡클라우드 웹 세션에서 방 목록과 첨부 파일명을 모아 스냅샷 JSON으로 저장한다.

drawer-api는 `Accept: application/json+javascript` 헤더와 로그인 쿠키가 있어야 응답한다(없으면 403).
전용 프로필(.browser-profile)의 Chrome에서 사용자가 직접 로그인하고, 요청은 톡클라우드 페이지 안에서 보낸다.
쿠키는 파일로 내보내지 않는다.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

BASE = "https://talkcloud.kakao.com"
API = "https://drawer-api.kakao.com"
PAGE_SIZE = 100

# 페이지 안에서 실행한다. 목록은 offset=마지막 항목의 drawerId로 이어 읽는다(hasMore가 false가 될 때까지).
JS_GET = """async (url) => {
  const r = await fetch(url, {credentials: 'include', headers: {Accept: 'application/json+javascript'}});
  return {status: r.status, body: r.ok ? await r.json() : null};
}"""
JS_FILES = """async ([api, chatId, joined, size, pauseMs]) => {
  const out = []; let offset = null;
  for (let page = 0; page < 1000; page++) {
    if (page > 0) await new Promise(r => setTimeout(r, pauseMs));
    const q = new URLSearchParams({verticalType: 'FILE', fetchCount: String(size), joined: String(joined), direction: 'ASC', chatId});
    if (offset !== null) q.set('offset', offset);
    const r = await fetch(api + '/v2/mediaFile/list?' + q, {credentials: 'include', headers: {Accept: 'application/json+javascript'}});
    if (!r.ok) return {status: r.status, items: out};
    const j = await r.json();
    out.push(...j.items.map(i => i.originalFileName).filter(Boolean));
    if (!j.hasMore || !j.items.length) return {status: 200, items: out};
    const next = String(j.items[j.items.length - 1].drawerId);
    if (next === offset) return {status: -1, items: out};
    offset = next;
  }
  return {status: -2, items: out};
}"""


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


def parse_file_names(payloads: list[dict]) -> set[str]:
    return {i["originalFileName"] for p in payloads for i in find_dicts(p, "originalFileName") if i["originalFileName"]}


def collect_snapshot(profile: Path, out: Path, limit: int | None = None, log=print, headed: bool = False) -> dict:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(profile), channel="chrome", headless=not headed)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(f"{BASE}/file")
            if headed:
                log("열린 Chrome 창에서 톡클라우드에 로그인하세요(로그인되어 있으면 그대로 기다리면 됩니다). 최대 5분 대기.")
            end = time.time() + (300 if headed else 15)
            while time.time() < end:
                try:
                    if page.url.startswith(BASE) and page.evaluate(JS_GET, f"{API}/user/info")["status"] == 200:
                        break
                except Exception:  # 로그인 화면으로 이동하는 중
                    pass
                time.sleep(2)
            else:
                raise RuntimeError("톡클라우드에 로그인되어 있지 않습니다. --headed로 실행해 로그인하세요")

            payloads = []
            for kind in ("FILE", "MEDIA"):
                res = page.evaluate(JS_GET, f"{API}/chat/list?verticalType={kind}")
                if res["status"] != 200:
                    raise RuntimeError(f"방 목록({kind}) 조회 실패: HTTP {res['status']}")
                payloads.append(res["body"])
            rooms = parse_rooms(payloads)
            chat_ids = {r["hashedChatId"]: r for pl in payloads[:1] for r in find_dicts(pl, "hashedChatId")}
            file_rooms = list(chat_ids)[:limit] if limit else list(chat_ids)
            log(f"방 {len(rooms)}개, 파일 목록이 있는 방 {len(chat_ids)}개")

            names: dict[str, list[str]] = {}
            for n, rid in enumerate(file_rooms, 1):
                room = chat_ids[rid]
                res = page.evaluate(JS_FILES, [API, room["chatId"], room.get("joined") is not False, PAGE_SIZE, 300])
                if res["status"] != 200:
                    raise RuntimeError(f"파일 목록 조회 실패(HTTP {res['status']}), {n}번째 방에서 중단")
                names[rid] = sorted(set(res["items"]))
                time.sleep(0.5)  # 방 사이 대기(서버 부담을 줄인다)
                if n % 20 == 0:
                    log(f"  파일 방 {n}/{len(file_rooms)}")
        finally:
            ctx.close()

    snapshot = {
        "rooms": [
            {"hashedChatId": rid, "title": r["title"], "chatType": r["chatType"], "files": names.get(rid, [])}
            for rid, r in rooms.items()
        ],
        "complete": limit is None,  # False면 일부 방의 파일명을 모으지 않은 시험용 스냅샷
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    return snapshot
