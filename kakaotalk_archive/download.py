"""톡클라우드의 첨부(파일)·미디어(사진·동영상)를 방 폴더로 받는다. 읽기 전용이며 서버의 항목은 건드리지 않는다.

로그인한 전용 프로필의 Chrome 안에서 목록을 조회하고, 각 항목의 `url`은 그 세션의 쿠키(메모리에서만 사용, 파일로 저장하지 않음)로
Python이 직접 디스크에 스트리밍해 받는다(큰 파일이 브라우저 드라이버 메모리를 거치면 메모리 부족으로 죽는다). 세션 없이는 401이다.
방마다 `attachments.json`에 항목 ID별 이름·크기·SHA-256을 적어 이어받기와 검증에 쓴다.
항목은 방 안에서 최대 `workers`개씩 동시에 받는다(기본 5). 요청마다 대기를 두고 429에는 속도를 늦추거나 멈춘다.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from .cloud import API, BASE, JS_GET, PAGE_SIZE
from .matcher import BACKUP_TYPES, CloudRoom
from .naming import attachment_name
from .store import room_dir

VERTICALS = {"FILE": "files", "MEDIA": "media"}
RETRY_WAITS = (2, 5, 15)  # 429·5xx·네트워크 오류 때 재시도 간격(초)
MAX_WORKERS = 5
CHUNK = 1 << 20  # 1MiB 단위로 디스크에 쓴다

JS_ITEMS = """async ([api, vertical, chatId, joined, size, pauseMs, direction, known]) => {
  const have = known ? new Set(known) : null;  // 최신순 조회에서 이미 받은 항목만 있는 페이지가 나오면 멈춘다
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


class AuthError(RuntimeError):
    """401/403: 로그인이 풀렸다. 재시도하지 않고 멈춘다."""


class RateLimited(RuntimeError):
    """429가 재시도 후에도 이어졌다. 서버 부담을 피하려고 이번 실행을 멈춘다(이어받기 가능)."""


class BudgetReached(RuntimeError):
    """--max-items/--max-gb에 도달해 정상적으로 멈춘다."""


@dataclass
class Fetched:
    """다운로드 한 번의 결과. 200이면 파일이 dest에 완전히 쓰여 있고 size·sha256이 채워진다."""

    status: int
    headers: dict = field(default_factory=dict)  # 키는 소문자
    size: int = 0
    sha256: str = ""


class Pacer:
    """요청 전에 무작위로 흔들린 대기를 둔다(작업자마다). 429·5xx를 만나면 대기를 두 배로 늘리고(상한 있음), 잘 받으면 서서히 되돌린다."""

    def __init__(self, delay: float = 0.5, max_delay: float = 8.0, sleep=asyncio.sleep, rand=random.random):
        self.base = self.delay = delay
        self.max_delay, self._sleep, self._rand = max_delay, sleep, rand
        self._ok = 0

    async def wait(self) -> None:
        if self.delay > 0:
            await self._sleep(self.delay * (0.5 + self._rand()))  # 0.5~1.5배

    def slow_down(self) -> None:
        self.delay = min(self.max_delay, max(self.delay, 0.5) * 2)
        self._ok = 0

    def ok(self) -> None:
        self._ok += 1
        if self._ok >= 50 and self.delay > self.base:
            self.delay, self._ok = max(self.base, self.delay / 2), 0


class Budget:
    """한 번의 실행에서 받을 상한. 0이면 제한 없음. 동시에 받는 중인 항목 때문에 작업자 수만큼 넘을 수 있다."""

    def __init__(self, max_items: int = 0, max_bytes: int = 0):
        self.max_items, self.max_bytes, self.items, self.bytes = max_items, max_bytes, 0, 0

    def check(self) -> None:
        if (self.max_items and self.items >= self.max_items) or (self.max_bytes and self.bytes >= self.max_bytes):
            raise BudgetReached

    def add(self, size: int) -> None:
        self.items += 1
        self.bytes += size


@dataclass
class Stats:
    downloaded: int = 0
    skipped: int = 0
    bytes: int = 0
    stopped: str = ""  # 상한·요청 제한으로 일찍 멈춘 이유
    rate_limited: bool = False
    size_differs: int = 0  # 서버가 메타데이터 크기와 다른 파일을 줘서 표시하고 저장한 수
    rooms_unchanged: int = 0  # 방 정보(항목 수·용량)가 그대로라 목록을 다시 읽지 않은 방×종류
    rooms_quick: int = 0  # 최신순으로 새 항목만 확인한 방×종류
    rooms_full: int = 0  # 전체 목록을 읽어 점검한 방×종류
    failed: list[str] = field(default_factory=list)  # "<방 ID> <종류> <항목 ID>: 사유"


def _retry_after(headers: dict) -> float | None:
    value = headers.get("retry-after")
    try:
        return max(0.0, min(300.0, float(value))) if value else None
    except ValueError:
        return None


async def fetch_with_retry(download, url: str, dest: Path, sleep=asyncio.sleep, pacer: Pacer | None = None) -> Fetched:
    """download(url, dest)는 Fetched를 돌려주고 200이면 dest에 파일을 쓴다.
    401/403은 AuthError, 429·5xx·예외·전송 끊김은 재시도한다(Retry-After가 있으면 그만큼 기다린다). 429가 끝내 이어지면 RateLimited."""
    last, limited = "", False
    for wait in (*RETRY_WAITS, None):
        wait_for = wait
        try:
            res = await download(url, dest)
            if res.status in (401, 403):
                raise AuthError(f"HTTP {res.status}: 로그인이 필요합니다")
            if res.status == 200:
                declared = res.headers.get("content-length")
                if declared and int(declared) != res.size:  # 전송 중 끊김: 다시 받는다
                    last, limited = f"잘림({res.size}/{declared})", False
                else:
                    if pacer:
                        pacer.ok()
                    return res
            else:
                last, limited = f"HTTP {res.status}", res.status == 429
                if res.status != 429 and res.status < 500:
                    break  # 재시도해도 소용없는 응답(404 등)
                if pacer:
                    pacer.slow_down()
                hinted = _retry_after(res.headers)
                if hinted is not None and wait is not None:
                    wait_for = max(wait, hinted)
        except AuthError:
            raise
        except Exception as exc:
            last, limited = type(exc).__name__, False
        dest.unlink(missing_ok=True)  # 받다 만 파일은 남기지 않는다
        if wait_for is not None:
            await sleep(wait_for)
    if limited:
        raise RateLimited("서버가 요청 제한(429)을 계속 돌려줘 멈춥니다. 시간을 두고 다시 실행하면 이어받습니다")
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


async def download_room(download, root: Path, room: CloudRoom, kind: str, items: list[dict], log=print, dry_run: bool = False,
                        pacer: Pacer | None = None, budget: Budget | None = None, stats: Stats | None = None,
                        workers: int = 1) -> Stats:
    """방의 한 종류(files/media)를 받는다. 작업자 workers개가 항목을 나눠 받는다(이벤트 루프 하나라 기록은 한 번에 하나씩 갱신)."""
    stats = stats if stats is not None else Stats()  # 호출자가 넘기면 중간에 멈춰도 받은 만큼 남는다
    directory = room_dir(root, room)
    folder = directory / VERTICALS[kind]
    index = load_index(directory)
    part = index.setdefault(VERTICALS[kind], {})
    todo = pending(items, part, folder)
    stats.skipped += len(items) - len(todo)
    if dry_run:
        stats.bytes += sum(int(i["size"] or 0) for i in todo)
        stats.downloaded += len(todo)
        return stats
    folder.mkdir(parents=True, exist_ok=True)

    queue, stop, done = deque(todo), [], [0]

    async def worker() -> None:
        while queue and not stop:
            it = queue.popleft()
            name = attachment_name(it["createdAt"], it["id"], it["originalFileName"], it["extension"])
            tmp = folder / (name + ".part")
            try:
                if budget:
                    budget.check()
                if pacer:
                    await pacer.wait()
                res = await fetch_with_retry(download, it["url"], tmp, pacer=pacer)
                tmp.replace(folder / name)
                record = {"name": name, "size": res.size, "sha256": res.sha256, "createdAt": it["createdAt"]}
                if it["size"] and res.size != int(it["size"]):
                    record["expectedSize"] = int(it["size"])  # 서버가 준 파일이 목록의 크기와 다르다(손상 아님, 검증 단계에서 의심으로 보고)
                    stats.size_differs += 1
                part[it["id"]] = record
                stats.downloaded += 1
                stats.bytes += res.size
                if budget:
                    budget.add(res.size)
            except (AuthError, RateLimited, BudgetReached) as exc:
                tmp.unlink(missing_ok=True)
                stop.append(exc)
                return
            except Exception as exc:
                tmp.unlink(missing_ok=True)
                stats.failed.append(f"{room.id} {kind} {it['id']}: {exc}")
            done[0] += 1
            if done[0] % 100 == 0:
                save_index(directory, index)
                log(f"    {done[0]}/{len(todo)}")

    await asyncio.gather(*(worker() for _ in range(max(1, min(workers, MAX_WORKERS)))))
    save_index(directory, index)
    if stop:
        raise stop[0]
    return stats


def sync_decision(previous: dict | None, now: dict, full: bool) -> str:
    """방×종류를 어떻게 확인할지. skip: 항목 수·용량이 지난번과 같다 / quick: 달라져서 최신순으로 새 항목만 확인 /
    full: 전체 점검 요청이거나 지난번 기록이 없어(첫 실행·중단) 전체 목록으로 점검."""
    if full or previous is None:
        return "full"
    return "skip" if previous == now else "quick"


def load_sync(root: Path) -> dict:
    path = root / "sync_state.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_sync(root: Path, state: dict) -> None:
    path = root / "sync_state.json"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8", newline="\n")
    tmp.replace(path)


def _stream(url: str, dest: Path, cookie: str, user_agent: str) -> Fetched:
    """블로킹 다운로드. 본문을 1MiB씩 dest에 쓰며 SHA-256을 계산한다(메모리를 쓰지 않는다)."""
    req = urllib.request.Request(url, headers={"Cookie": cookie, "User-Agent": user_agent, "Referer": BASE + "/"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            digest, size = hashlib.sha256(), 0
            with open(dest, "wb") as out:
                while chunk := resp.read(CHUNK):
                    out.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            return Fetched(resp.status, headers, size, digest.hexdigest())
    except urllib.error.HTTPError as exc:
        return Fetched(exc.code, {k.lower(): v for k, v in exc.headers.items()})


async def run_download(profile: Path, root: Path, rooms_filter: set[str] | None, policy, limit_rooms: int | None,
                       dry_run: bool, headed: bool, log=print, delay: float = 0.5, max_items: int = 0, max_gb: float = 0,
                       workers: int = MAX_WORKERS, full: bool = False) -> Stats:
    from playwright.async_api import async_playwright

    for stale in root.glob("*/*/*.part"):  # 이전 실행이 비정상 종료하며 남긴 받다 만 파일
        stale.unlink(missing_ok=True)
    total = Stats()
    pacer = Pacer(delay)
    budget = Budget(max_items, int(max_gb * 1e9))
    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(str(profile), channel="chrome", headless=not headed)
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto(f"{BASE}/file")
            loop = asyncio.get_running_loop()
            deadline = loop.time() + (300 if headed else 15)
            while True:
                try:
                    if page.url.startswith(BASE) and (await page.evaluate(JS_GET, f"{API}/user/info"))["status"] == 200:
                        break
                except Exception:
                    pass
                if loop.time() > deadline:
                    raise AuthError("톡클라우드에 로그인되어 있지 않습니다. `snapshot --headed`로 로그인한 뒤 다시 실행하세요")
                await asyncio.sleep(2)

            lists = {}
            for kind in VERTICALS:
                res = await page.evaluate(JS_GET, f"{API}/chat/list?verticalType={kind}")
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
            log(f"대상 {len(targets)}개 (방×종류), 동시 {min(workers, MAX_WORKERS)}개{' — 시험(받지 않음)' if dry_run else ''}")

            user_agent = await page.evaluate("navigator.userAgent")

            async def download(url: str, dest: Path) -> Fetched:
                cookies = await ctx.cookies(url)  # 요청마다 현재 세션의 쿠키를 읽는다(메모리에서만 사용)
                cookie = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
                return await asyncio.to_thread(_stream, url, dest, cookie, user_agent)

            sync = load_sync(root)
            for n, (kind, r) in enumerate(targets, 1):
                rid = r["hashedChatId"]
                now = {"count": int(r["count"]), "size": int(r["size"])}
                mode = sync_decision(sync.get(kind, {}).get(rid), now, full)
                if mode == "skip":
                    total.rooms_unchanged += 1
                    continue
                room = CloudRoom(rid, r["title"], r["chatType"], frozenset())
                known = list(load_index(room_dir(root, room)).get(VERTICALS[kind], {})) if mode == "quick" else None
                total.rooms_quick += mode == "quick"
                total.rooms_full += mode == "full"
                await pacer.wait()
                res = await page.evaluate(JS_ITEMS, [API, kind, r["chatId"], r.get("joined") is not False, PAGE_SIZE,
                                                     int(delay * 1000), "DESC" if mode == "quick" else "ASC", known])
                if res["status"] != 200:
                    total.failed.append(f"{rid} {kind}: 목록 조회 HTTP {res['status']}")
                    continue
                s = Stats()
                stop = False
                try:
                    await download_room(download, root, room, kind, res["items"], log, dry_run, pacer, budget, stats=s, workers=workers)
                except BudgetReached:
                    total.stopped, stop = "이번 실행의 상한(--max-items/--max-gb)에 도달해 멈춤. 다시 실행하면 이어서 받습니다", True
                except RateLimited as exc:
                    total.stopped, total.rate_limited, stop = str(exc), True, True
                total.downloaded += s.downloaded
                total.skipped += s.skipped
                total.bytes += s.bytes
                total.size_differs += s.size_differs
                total.failed += s.failed
                if n % 10 == 0 or s.downloaded:
                    log(f"  [{n}/{len(targets)}] {kind} 새로 {s.downloaded}, 건너뜀 {s.skipped}, 실패 {len(s.failed)} "
                        f"(누계 {total.downloaded}개, {total.bytes / 1e9:.2f} GB)")
                if not stop and not s.failed and not dry_run:  # 끝까지 잘 받은 방만 '확인함'으로 기록한다
                    sync.setdefault(kind, {})[rid] = now
                    save_sync(root, sync)
                if stop:
                    break
        finally:
            await ctx.close()
    return total
