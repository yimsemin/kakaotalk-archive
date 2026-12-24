import asyncio
import hashlib
import json
import os

import pytest

from kakaotalk_archive.cloud import AuthError
from kakaotalk_archive.download import (
    Budget,
    BudgetReached,
    Fetched,
    Pacer,
    RateLimited,
    Stats,
    download_room,
    fetch_with_retry,
    pending,
)
from kakaotalk_archive.matcher import CloudRoom

ROOM = CloudRoom("rid", "방", "MultiChat", frozenset())
quiet = lambda *_: None  # noqa: E731


class Resp:
    """서버 응답의 모양. wrap()이 실제 다운로더처럼 파일을 쓰고 Fetched로 바꾼다."""

    def __init__(self, status, data=b"", length=None, headers=None):
        self.status, self.data = status, data
        self.headers = dict(headers or {})
        if length is not None:
            self.headers["content-length"] = str(length)


def wrap(get):
    """get(url)이 Resp를 돌려주는 비동기 함수를 download(url, dest) 모양으로 바꾼다."""

    async def download(url, dest):
        r = await get(url)
        if r.status == 200:
            dest.write_bytes(r.data)
            return Fetched(200, r.headers, len(r.data), hashlib.sha256(r.data).hexdigest())
        return Fetched(r.status, r.headers)

    return download


def seq(*responses):
    it = iter(responses)

    async def get(url):
        r = next(it)
        if isinstance(r, Exception):
            raise r
        return r

    return wrap(get)


def static(resp_for):
    async def get(url):
        return resp_for(url)

    return wrap(get)


def sleeper(waits):
    async def sleep(seconds):
        waits.append(seconds)

    return sleep


def item(i, data=b"abc", name="f.txt"):
    return {"id": str(i), "createdAt": "1700000000000", "originalFileName": name, "extension": "txt",
            "size": str(len(data)), "url": f"https://x/{i}", "contentType": "FILE", "mimeType": None}


def test_fetch_retries_server_errors_but_stops_on_auth_and_404(tmp_path):
    dest, waits = tmp_path / "a.part", []
    sleep = sleeper(waits)
    res = asyncio.run(fetch_with_retry(seq(Resp(503), RuntimeError("net"), Resp(200, b"ok")), "u", dest, sleep))
    assert res.size == 2 and dest.read_bytes() == b"ok" and waits == [2, 5]
    with pytest.raises(AuthError):
        asyncio.run(fetch_with_retry(seq(Resp(403)), "u", dest, sleep))
    calls = []

    async def not_found(url):
        calls.append(1)
        return Resp(404)

    with pytest.raises(RuntimeError):
        asyncio.run(fetch_with_retry(wrap(not_found), "u", dest, sleep))
    assert len(calls) == 1  # 404는 재시도하지 않는다


def test_download_room_saves_verifies_and_resumes(tmp_path):
    data = {"https://x/1": b"hello", "https://x/2": b"world!"}
    items = [item(1, b"hello"), item(2, b"world!", "g.txt")]

    s = asyncio.run(download_room(static(lambda url: Resp(200, data[url])), tmp_path, ROOM, "FILE", items, log=quiet))
    assert (s.downloaded, s.skipped, s.failed) == (2, 0, [])
    folder = tmp_path / "rid_방"
    index = json.loads((folder / "attachments.json").read_text(encoding="utf-8"))["files"]
    rec = index["1"]
    assert (folder / "files" / rec["name"]).read_bytes() == b"hello"
    assert rec["sha256"] == hashlib.sha256(b"hello").hexdigest()

    path = folder / "files" / rec["name"]
    assert path.stat().st_mtime == 1700000000  # 수정 시각 = 방에 올라온 시각
    os.utime(path, (1, 1))

    def must_not_fetch(url):
        pytest.fail("다시 받으면 안 됨")

    again = asyncio.run(download_room(static(must_not_fetch), tmp_path, ROOM, "FILE", items, log=quiet))
    assert (again.downloaded, again.skipped) == (0, 2)
    assert path.stat().st_mtime == 1700000000  # 이미 받은 파일도 바로잡는다

    path.write_bytes(b"he")  # 크기가 다르면 다시 받는다
    assert [i["id"] for i in pending(items, index, folder / "files")] == ["1"]
    path.unlink()  # 파일이 사라지면 다시 받는다
    assert [i["id"] for i in pending(items, index, folder / "files")] == ["1"]


def test_size_differing_from_metadata_is_saved_and_flagged(tmp_path):
    s = asyncio.run(download_room(static(lambda url: Resp(200, b"short", 5)), tmp_path, ROOM, "MEDIA", [item(1, b"longer data")], log=quiet))
    assert (s.downloaded, s.size_differs, s.failed) == (1, 1, [])
    rec = json.loads((tmp_path / "rid_방" / "attachments.json").read_text(encoding="utf-8"))["media"]["1"]
    assert rec["size"] == 5 and rec["expectedSize"] == 11


def test_truncated_transfer_is_retried_then_fails_without_leftover(tmp_path, monkeypatch):
    monkeypatch.setattr("kakaotalk_archive.download.RETRY_WAITS", (0, 0, 0))
    s = asyncio.run(download_room(static(lambda url: Resp(200, b"abc", 10)), tmp_path, ROOM, "FILE", [item(1)], log=quiet))
    assert s.downloaded == 0 and "잘림" in s.failed[0]
    assert not list((tmp_path / "rid_방" / "files").iterdir())  # .part도 남기지 않는다


def test_dry_run_counts_without_writing(tmp_path):
    def must_not_fetch(url):
        pytest.fail("받으면 안 됨")

    s = asyncio.run(download_room(static(must_not_fetch), tmp_path, ROOM, "FILE", [item(1, b"12345")], dry_run=True))
    assert (s.downloaded, s.bytes) == (1, 5) and not (tmp_path / "rid_방" / "files").exists()


def test_pacer_jitters_slows_on_limit_and_recovers():
    waits = []
    pacer = Pacer(1.0, max_delay=4.0, sleep=sleeper(waits), rand=lambda: 0.0)
    asyncio.run(pacer.wait())
    assert waits == [0.5]  # 기본 대기의 0.5배(흔들림 최소)
    pacer.slow_down()
    pacer.slow_down()
    pacer.slow_down()
    assert pacer.delay == 4.0  # 상한
    for _ in range(50):
        pacer.ok()
    assert pacer.delay == 2.0  # 잘 받으면 절반씩 되돌린다


def test_retry_after_is_honored_and_slows_pacer(tmp_path):
    pacer, waits = Pacer(0.5), []
    asyncio.run(fetch_with_retry(seq(Resp(429, headers={"retry-after": "30"}), Resp(200, b"ok")), "u", tmp_path / "a.part", sleeper(waits), pacer))
    assert waits == [30.0] and pacer.delay == 1.0


def test_budget_stops_and_keeps_index_and_partial_stats(tmp_path):
    items = [item(1), item(2), item(3)]
    partial = Stats()
    with pytest.raises(BudgetReached):
        asyncio.run(download_room(static(lambda url: Resp(200, b"abc")), tmp_path, ROOM, "FILE", items, log=quiet,
                                  budget=Budget(max_items=2), stats=partial))
    saved = json.loads((tmp_path / "rid_방" / "attachments.json").read_text(encoding="utf-8"))["files"]
    assert sorted(saved) == ["1", "2"] and partial.downloaded == 2  # 상한까지 받은 것은 기록되고 합계에 남는다


def test_workers_download_concurrently_but_never_more_than_limit(tmp_path):
    running, peak = [0], [0]

    async def get(url):
        running[0] += 1
        peak[0] = max(peak[0], running[0])
        await asyncio.sleep(0.01)
        running[0] -= 1
        return Resp(200, b"abc")

    items = [item(i) for i in range(1, 21)]
    s = asyncio.run(download_room(wrap(get), tmp_path, ROOM, "FILE", items, log=quiet, workers=5))
    assert s.downloaded == 20 and 2 <= peak[0] <= 5
    saved = json.loads((tmp_path / "rid_방" / "attachments.json").read_text(encoding="utf-8"))["files"]
    assert len(saved) == 20  # 동시에 받아도 기록이 빠지지 않는다


def test_rate_limit_stops_all_workers(tmp_path, monkeypatch):
    monkeypatch.setattr("kakaotalk_archive.download.RETRY_WAITS", (0, 0, 0))
    started = set()

    async def get(url):
        started.add(url)
        if url.endswith("/1"):
            return Resp(429)
        await asyncio.sleep(0.01)
        return Resp(200, b"abc")

    with pytest.raises(RateLimited):
        asyncio.run(download_room(wrap(get), tmp_path, ROOM, "FILE", [item(i) for i in range(1, 31)], log=quiet, workers=5))
    assert len(started) < 30  # 한 작업자가 429로 멈추면 나머지도 새 항목을 시작하지 않는다


def test_sync_decision_skips_unchanged_checks_changed_and_fully_checks_unknown():
    from kakaotalk_archive.download import sync_decision

    sig = {"count": 5, "size": 100}
    assert sync_decision(sig, sig, False) == "skip"
    assert sync_decision(sig, {"count": 6, "size": 150}, False) == "quick"
    assert sync_decision(sig, {"count": 5, "size": 101}, False) == "quick"  # 같은 개수라도 용량이 달라지면 확인한다
    assert sync_decision(None, sig, False) == "full"  # 첫 실행·중단 뒤에는 전체로 점검한다
    assert sync_decision(sig, sig, True) == "full"  # 전체 점검 요청


def test_room_with_failed_downloads_is_not_marked_checked_and_is_retried(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager

    from kakaotalk_archive import download as dl
    from kakaotalk_archive.config import Policy

    chat = {"hashedChatId": "rid", "chatId": "c", "title": "방", "chatType": "MultiChat", "count": 1, "size": 3, "joined": True}

    class Page:
        async def evaluate(self, js, arg=None):
            return "UA"

    class Ctx:
        async def cookies(self, url):
            return []

    @asynccontextmanager
    async def session(profile, headed, log):
        yield Ctx(), Page()

    async def lists(page):
        return {"FILE": {"items": [chat]}, "MEDIA": {"items": []}}

    listed = [item(1)]

    async def items(page, kind, chat, pause_ms, direction="ASC", known=None):
        return {"status": 200, "items": listed}

    server = {"status": 404}

    def stream(url, dest, cookie, user_agent):
        if server["status"] != 200:
            return Fetched(server["status"])
        dest.write_bytes(b"abc")
        return Fetched(200, {}, 3, hashlib.sha256(b"abc").hexdigest())

    for name, fake in (("open_session", session), ("fetch_chat_lists", lists), ("list_items", items), ("_stream", stream)):
        monkeypatch.setattr(dl, name, fake)
    events = []

    def run(dry_run=False, **options):
        events.clear()
        return asyncio.run(dl.run_download(None, tmp_path, None, Policy(), None, dry_run, False, log=quiet, delay=0,
                                           progress=lambda phase, download: events.append(download), **options))

    assert len(run().failed) == 1 and not (tmp_path / "sync_state.json").exists()  # 실패한 방은 '확인함'으로 기록하지 않는다
    assert (events[0]["total"], events[-1]["total"], events[-1]["checked"], events[-1]["failed"]) == (None, 1, 1, 1)
    assert run(dry_run=True).downloaded == 1
    assert events[-1]["dryRun"] and events[-1]["checked"] == 1
    assert not (tmp_path / "sync_state.json").exists()
    server["status"] = 200
    second = run()
    assert (second.downloaded, second.failed) == (1, [])
    assert (events[-1]["checked"], events[-1]["downloaded"], events[-1]["bytes"]) == (1, 1, 3)
    assert run().rooms_unchanged == 1  # 끝까지 잘 받은 뒤에는 바뀌지 않은 방을 다시 조회하지 않는다
    assert (events[-1]["checked"], events[-1]["downloaded"]) == (1, 0)
    listed.extend([item(2), item(3)])
    assert run(full=True, max_items=1, workers=1).stopped
    assert (events[-1]["checked"], events[-1]["downloaded"]) == (0, 1)
    assert events[-1]["stopReason"]
    assert run(full=True).failed == []
    listed.extend([item(4), item(5)])
    chat.update(count=5, size=15)
    assert run(max_items=1, workers=1).stopped  # 새 항목을 받는 도중 멈추면
    resumed = run()
    assert (resumed.rooms_full, resumed.rooms_quick) == (1, 0)  # 다음에는 빠른 확인이 아니라 전체 목록으로 남은 항목을 찾는다
    assert run().rooms_unchanged == 1
