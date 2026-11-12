"""톡클라우드의 첨부(파일)·미디어(사진·동영상)를 방 폴더로 받는다. 읽기 전용이며 서버의 항목은 건드리지 않는다.

로그인한 전용 프로필의 Chrome 안에서 목록을 조회하고 각 항목의 `url`을 같은 세션으로 받는다(세션 없이는 401).
방마다 `attachments.json`에 항목 ID별 이름·크기·SHA-256을 적어 이어받기와 검증에 쓴다.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from .cloud import API, BASE, JS_GET, PAGE_SIZE
from .matcher import BACKUP_TYPES, CloudRoom
from .naming import attachment_name
from .store import room_dir

VERTICALS = {"FILE": "files", "MEDIA": "media"}
RETRY_WAITS = (2, 5, 15)  # 429·5xx·네트워크 오류 때 재시도 간격(초)

JS_ITEMS = """async ([api, vertical, chatId, joined, size]) => {
  const out = []; let offset = null;
  for (let page = 0; page < 5000; page++) {
    const q = new URLSearchParams({verticalType: vertical, fetchCount: String(size), joined: String(joined), direction: 'ASC', chatId});
    if (offset !== null) q.set('offset', offset);
    const r = await fetch(api + '/v2/mediaFile/list?' + q, {credentials: 'include', headers: {Accept: 'application/json+javascript'}});
    if (!r.ok) return {status: r.status, items: out};
    const j = await r.json();
    out.push(...j.items.map(i => ({id: String(i.id), createdAt: i.createdAt, originalFileName: i.originalFileName || null,
      extension: i.extension || null, size: i.size, url: i.url, contentType: i.contentType, mimeType: i.mimeType || null})));
    if (!j.hasMore || !j.items.length) return {status: 200, items: out};
    const next = String(j.items[j.items.length - 1].drawerId);
    if (next === offset) return {status: -1, items: out};
    offset = next;
  }
  return {status: -2, items: out};
}"""


class AuthError(RuntimeError):
    """401/403: 로그인이 풀렸다. 재시도하지 않고 멈춘다."""


@dataclass
class Stats:
    downloaded: int = 0
    skipped: int = 0
    bytes: int = 0
    size_differs: int = 0  # 서버가 메타데이터 크기와 다른 파일을 줘서 표시하고 저장한 수
    failed: list[str] = field(default_factory=list)  # "<방 ID> <종류> <항목 ID>: 사유"


def fetch_with_retry(get, url: str, sleep=time.sleep) -> bytes:
    """get(url)은 status·body()를 가진 응답을 돌려준다. 401/403은 AuthError, 429·5xx·예외는 재시도한다."""
    last = ""
    for wait in (*RETRY_WAITS, None):
        try:
            resp = get(url)
            if resp.status in (401, 403):
                raise AuthError(f"HTTP {resp.status}: 로그인이 필요합니다")
            if resp.status == 200:
                body = resp.body()
                declared = (getattr(resp, "headers", None) or {}).get("content-length")
                if declared and int(declared) != len(body):  # 전송 중 끊김: 다시 받는다
                    last = f"잘림({len(body)}/{declared})"
                else:
                    return body
            else:
                last = f"HTTP {resp.status}"
            if resp.status != 200 and resp.status != 429 and resp.status < 500:
                break  # 재시도해도 소용없는 응답(404 등)
        except AuthError:
            raise
        except Exception as exc:
            last = type(exc).__name__
        if wait is not None:
            sleep(wait)
    raise RuntimeError(last or "다운로드 실패")


def load_index(directory: Path) -> dict:
    path = directory / "attachments.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"files": {}, "media": {}}


def save_index(directory: Path, index: dict) -> None:
    path = directory / "attachments.json"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    tmp.replace(path)


def pending(items: list[dict], index_part: dict, folder: Path) -> list[dict]:
    """아직 받지 않았거나 파일이 없거나 크기가 다른 항목."""
    todo = []
    for it in items:
        rec = index_part.get(it["id"])
        if rec and (folder / rec["name"]).exists() and (folder / rec["name"]).stat().st_size == rec["size"]:
            continue
        todo.append(it)
    return todo


def download_room(get, root: Path, room: CloudRoom, kind: str, items: list[dict], log=print, dry_run: bool = False) -> Stats:
    stats = Stats()
    directory = room_dir(root, room)
    folder = directory / VERTICALS[kind]
    index = load_index(directory)
    part = index.setdefault(VERTICALS[kind], {})
    todo = pending(items, part, folder)
    stats.skipped = len(items) - len(todo)
    if dry_run:
        stats.bytes = sum(int(i["size"] or 0) for i in todo)
        stats.downloaded = len(todo)
        return stats
    folder.mkdir(parents=True, exist_ok=True)
    for n, it in enumerate(todo, 1):
        name = attachment_name(it["createdAt"], it["id"], it["originalFileName"], it["extension"])
        try:
            body = fetch_with_retry(get, it["url"])
            tmp = folder / (name + ".part")
            tmp.write_bytes(body)
            tmp.replace(folder / name)
            record = {"name": name, "size": len(body), "sha256": hashlib.sha256(body).hexdigest(), "createdAt": it["createdAt"]}
            if it["size"] and len(body) != int(it["size"]):
                record["expectedSize"] = int(it["size"])  # 서버가 준 파일이 목록의 크기와 다르다(손상 아님, 검증 단계에서 의심으로 보고)
                stats.size_differs += 1
            part[it["id"]] = record
            stats.downloaded += 1
            stats.bytes += len(body)
        except AuthError:
            save_index(directory, index)
            raise
        except Exception as exc:
            stats.failed.append(f"{room.id} {kind} {it['id']}: {exc}")
        if n % 50 == 0:
            save_index(directory, index)
            log(f"    {n}/{len(todo)}")
    save_index(directory, index)
    return stats


def run_download(profile: Path, root: Path, rooms_filter: set[str] | None, policy, limit_rooms: int | None,
                 dry_run: bool, headed: bool, log=print) -> Stats:
    from playwright.sync_api import sync_playwright

    total = Stats()
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(profile), channel="chrome", headless=not headed)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(f"{BASE}/file")
            deadline = time.time() + (300 if headed else 15)
            while time.time() < deadline:
                try:
                    if page.url.startswith(BASE) and page.evaluate(JS_GET, f"{API}/user/info")["status"] == 200:
                        break
                except Exception:
                    pass
                time.sleep(2)
            else:
                raise AuthError("톡클라우드에 로그인되어 있지 않습니다. `snapshot --headed`로 로그인한 뒤 다시 실행하세요")

            lists = {}
            for kind in VERTICALS:
                res = page.evaluate(JS_GET, f"{API}/chat/list?verticalType={kind}")
                if res["status"] != 200:
                    raise RuntimeError(f"방 목록({kind}) 조회 실패: HTTP {res['status']}")
                lists[kind] = res["body"]["items"]
            targets = []
            for kind, rooms in lists.items():
                for r in rooms:
                    if (r.get("chatType") in BACKUP_TYPES and (not rooms_filter or r["hashedChatId"] in rooms_filter)
                            and policy.includes(r["hashedChatId"])):
                        targets.append((kind, r))
            if limit_rooms:
                targets = targets[:limit_rooms]
            log(f"대상 {len(targets)}개 (방×종류){' — 시험(받지 않음)' if dry_run else ''}")

            def get(url):
                return ctx.request.get(url, timeout=180_000)

            for n, (kind, r) in enumerate(targets, 1):
                res = page.evaluate(JS_ITEMS, [API, kind, r["chatId"], r.get("joined") is not False, PAGE_SIZE])
                if res["status"] != 200:
                    total.failed.append(f"{r['hashedChatId']} {kind}: 목록 조회 HTTP {res['status']}")
                    continue
                room = CloudRoom(r["hashedChatId"], r["title"], r["chatType"], frozenset())
                s = download_room(get, root, room, kind, res["items"], log, dry_run)
                total.downloaded += s.downloaded
                total.skipped += s.skipped
                total.bytes += s.bytes
                total.size_differs += s.size_differs
                total.failed += s.failed
                if n % 10 == 0 or s.downloaded:
                    log(f"  [{n}/{len(targets)}] {kind} 새로 {s.downloaded}, 건너뜀 {s.skipped}, 실패 {len(s.failed)}")
        finally:
            ctx.close()
    return total
