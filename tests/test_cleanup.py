import asyncio
import csv
import hashlib
from contextlib import asynccontextmanager
from datetime import datetime

import pytest

from kakaotalk_archive import cleanup
from kakaotalk_archive.cleanup import (CleanupError, build_plan, read_list, run_cleanup, run_cleanup_list, suggest, trash_body,
                                       trash_candidates, write_list)
from kakaotalk_archive.config import Policy
from kakaotalk_archive.jsonio import read_json, write_json

RID = "room1"
quiet = lambda *_: None  # noqa: E731


def make_room(tmp_path, items):
    """items: {id: bytes}. 방 폴더 files/에 파일을 쓰고 attachments.json을 만든다."""
    d = tmp_path / f"{RID}_방"
    (d / "files").mkdir(parents=True)
    files = {}
    for n, (iid, data) in enumerate(items.items()):
        name = f"{n}_{iid}.bin"
        (d / "files" / name).write_bytes(data)
        files[iid] = {"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "createdAt": str(n)}
    write_json(d / "attachments.json", {"files": files, "media": {}})
    return d


class FakePage:
    """서버: 항목 목록을 돌려주고, /trashcan 요청을 기록한다."""

    def __init__(self, server_items, trash_status=200):
        self.items, self.trash_status, self.trashed = dict(server_items), trash_status, []

    async def evaluate(self, js, arg):
        assert js is cleanup.JS_TRASH
        if self.trash_status == 200:
            for c in arg[1]["trashContents"]:
                self.trashed.append(c["id"])
                self.items.pop(c["id"], None)
        return {"status": self.trash_status}


@pytest.fixture
def fake_server(monkeypatch):
    async def server_items(page, kind, room_id, pause_ms):
        return {i: {"id": i, "size": s} for i, s in page.items.items()}

    monkeypatch.setattr(cleanup, "_server_items", server_items)


def test_plan_keeps_only_verified_local_files(tmp_path):
    d = make_room(tmp_path, {"a": b"aaa", "b": b"bbb", "c": b"ccc", "d": b"ddd"})
    index = read_json(d / "attachments.json")
    (d / "files" / index["files"]["b"]["name"]).unlink()  # 파일 없음
    (d / "files" / index["files"]["c"]["name"]).write_bytes(b"xxx")  # 내용이 바뀜(크기는 같음)
    index["files"]["d"]["expectedSize"] = 99  # 서버 크기와 달랐던 항목
    write_json(d / "attachments.json", index)
    plan = build_plan(d, RID, ("FILE",))
    assert [c.id for c in plan.candidates] == ["a"]
    assert len(plan.skipped) == 3


def test_token_changes_with_candidates(tmp_path):
    d = make_room(tmp_path, {"a": b"aaa", "b": b"bbb"})
    assert build_plan(d, RID, ("FILE",)).token != build_plan(d, RID, ("FILE",), limit=1).token


def test_dry_run_and_wrong_token_never_open_a_session(tmp_path, monkeypatch):
    make_room(tmp_path, {"a": b"aaa"})
    monkeypatch.setattr(cleanup, "open_session", lambda *a, **k: pytest.fail("접속하면 안 됨"))
    policy = Policy(cleanup_allow={RID})
    plan = asyncio.run(run_cleanup(None, tmp_path, RID, policy, ("FILE",), 0, None, log=quiet))
    assert read_json(tmp_path / "cleanup_plan.json")["token"] == plan.token
    with pytest.raises(CleanupError, match="토큰"):
        asyncio.run(run_cleanup(None, tmp_path, RID, policy, ("FILE",), 0, "wrong", log=quiet))


def test_room_outside_allow_list_is_refused(tmp_path):
    make_room(tmp_path, {"a": b"aaa"})
    with pytest.raises(CleanupError, match="allow"):
        asyncio.run(run_cleanup(None, tmp_path, RID, Policy(), ("FILE",), 0, None, log=quiet))


def test_candidate_changed_during_server_lookup_blocks_post(tmp_path, monkeypatch):
    directory = make_room(tmp_path, {"a": b"aaa"})
    page = FakePage({"a": 3})
    token = build_plan(directory, RID, ("FILE",)).token

    @asynccontextmanager
    async def session(*_):
        yield None, page

    async def server_items(*_):
        (directory / "files" / "0_a.bin").write_bytes(b"bbb")
        return {"a": {"id": "a", "size": 3}}

    monkeypatch.setattr(cleanup, "open_session", session)
    monkeypatch.setattr(cleanup, "_server_items", server_items)
    with pytest.raises(CleanupError, match="후보와 맞지 않습니다"):
        asyncio.run(run_cleanup(None, tmp_path, RID, Policy(cleanup_allow={RID}), ("FILE",), 0, token, log=quiet))
    assert page.trashed == []
    assert "trashedAt" not in read_json(directory / "attachments.json")["files"]["a"]


def test_room_approval_moves_exact_review_when_candidates_are_unchanged(tmp_path, monkeypatch, fake_server):
    directory = make_room(tmp_path, {"a": b"aaa", "b": b"bbb"})
    page = FakePage({"a": 3, "b": 3})
    token = build_plan(directory, RID, ("FILE",), limit=1).token

    @asynccontextmanager
    async def session(*_):
        yield None, page

    monkeypatch.setattr(cleanup, "open_session", session)
    asyncio.run(run_cleanup(None, tmp_path, RID, Policy(cleanup_allow={RID}), ("FILE",), 1, token, log=quiet))
    assert page.trashed == ["a"]
    records = read_json(directory / "attachments.json")["files"]
    assert "trashedAt" in records["a"] and "trashedAt" not in records["b"]
    assert (directory / "files" / "0_a.bin").read_bytes() == b"aaa"


def test_trash_sends_only_candidates_and_confirms_removal(tmp_path, fake_server):
    d = make_room(tmp_path, {"a": b"aaa", "b": b"bbb"})
    page = FakePage({"a": 3, "b": 3, "other": 5})  # 후보가 아닌 항목은 건드리지 않는다
    plan = build_plan(d, RID, ("FILE",), limit=1)
    done = asyncio.run(trash_candidates(page, plan, quiet, pause=0))
    assert page.trashed == ["a"] and [c.id for c in done] == ["a"]
    assert trash_body(done) == {"trashContents": [{"id": "a", "source": "TALK", "type": "FILE"}]}


def test_server_mismatch_or_failure_stops(tmp_path, fake_server):
    d = make_room(tmp_path, {"a": b"aaa"})
    plan = build_plan(d, RID, ("FILE",))
    page = FakePage({"a": 4})  # 서버 크기가 다르면 아무것도 보내지 않는다
    with pytest.raises(CleanupError, match="달라"):
        asyncio.run(trash_candidates(page, plan, quiet, pause=0))
    assert page.trashed == []
    with pytest.raises(CleanupError, match="HTTP 500"):
        asyncio.run(trash_candidates(FakePage({"a": 3}, trash_status=500), plan, quiet, pause=0))


def test_mark_trashed_excludes_from_next_plan(tmp_path):
    d = make_room(tmp_path, {"a": b"aaa", "b": b"bbb"})
    plan = build_plan(d, RID, ("FILE",), limit=1)
    cleanup.mark_trashed(d, plan.candidates)
    assert [c.id for c in build_plan(d, RID, ("FILE",)).candidates] == ["b"]
    assert (d / "files" / plan.candidates[0].name).exists()  # 로컬 파일은 남는다


def test_list_moves_only_listed_items_and_skips_server_mismatch(tmp_path, monkeypatch, fake_server):
    d = make_room(tmp_path, {"a": b"aaa", "b": b"bbb", "c": b"ccc"})  # c는 목록에 없다
    listing = tmp_path / "list.csv"
    listing.write_text(f"방 ID,백업 파일명\n{RID},0_a.bin\n{RID},1_b.bin\n{RID},없는파일.bin\n", encoding="utf-8-sig")
    page = FakePage({"a": 3, "c": 3})  # b는 서버에 없다

    @asynccontextmanager
    async def session(*_):
        yield None, page

    monkeypatch.setattr(cleanup, "open_session", session)

    def run(token, policy=Policy(cleanup_allow={RID})):
        return asyncio.run(run_cleanup_list(None, tmp_path, listing, policy, ("FILE",), 0, token, log=quiet))

    plans = run(None)
    assert [c.id for c in plans[0].candidates] == ["a", "b"] and len(plans[0].skipped) == 1
    assert page.trashed == []
    run(read_json(tmp_path / "cleanup_plan.json")["token"])
    assert page.trashed == ["a"]
    files = read_json(d / "attachments.json")["files"]
    assert [i for i, rec in files.items() if "trashedAt" in rec] == ["a"]
    with pytest.raises(CleanupError, match="allow"):
        run(None, Policy())


def test_failure_midway_records_what_was_moved(tmp_path, monkeypatch, fake_server):
    d = make_room(tmp_path, {"a": b"aaa", "b": b"bbb"})
    monkeypatch.setattr(cleanup, "BATCH", 1)

    class FailsSecond(FakePage):
        async def evaluate(self, js, arg):
            if self.trashed:
                return {"status": 500}
            return await super().evaluate(js, arg)

    moved = []
    plan = build_plan(d, RID, ("FILE",))
    with pytest.raises(CleanupError, match="HTTP 500"):
        asyncio.run(trash_candidates(FailsSecond({"a": 3, "b": 3}), plan, quiet, pause=0, on_done=moved.extend))
    assert [c.id for c in moved] == ["a"]


def test_suggest_filters_and_writes_a_list_cleanup_can_read(tmp_path):
    d = make_room(tmp_path, {"small": b"a", "big": b"bbbbb", "moved": b"cccccc", "gone": b"ddddddd", "new": b"eeeeeeee"})
    index = read_json(d / "attachments.json")
    index["files"]["moved"]["trashedAt"] = "2026-01-01T00:00:00+09:00"
    (d / "files" / index["files"]["gone"]["name"]).unlink()
    index["files"]["new"]["createdAt"] = "1900000000000"  # 2030년
    write_json(d / "attachments.json", index)
    items = suggest(tmp_path, ("FILE",), older_than=datetime(2000, 1, 1), min_bytes=2)
    assert [s.name for s in items] == [index["files"]["big"]["name"]]
    out = tmp_path / "list.csv"
    write_list(out, items)
    assert read_list(out) == {RID: {index["files"]["big"]["name"]}}
    with pytest.raises(CleanupError, match="덮어쓰지"):
        write_list(out, items)


def test_candidate_csv_protects_excel_text_and_preserves_original_identifiers(tmp_path):
    room_id = "001234567890123456"
    title = ' ＋회의, "자료"'
    names = ("=회의.txt", "'보고서.txt", " 0012.txt ", "20260101-000000_1,자료.pdf")
    items = [cleanup.Suggestion(room_id, title, "FILE", name, 1, datetime(2026, 1, 1)) for name in names]
    out = tmp_path / "candidates.csv"
    write_list(out, items)

    contents = out.read_text(encoding="utf-8-sig")
    assert f'"\t{room_id}","\t=회의.txt"' in contents
    rows = list(csv.reader(contents.splitlines()))
    assert [row[:3] for row in rows[1:]] == [[f"\t{room_id}", f"\t{name}", f"\t{title}"] for name in names]
    assert read_list(out) == {room_id: set(names)}


def test_list_outside_allow_shows_every_room_with_title(tmp_path):
    for n in range(7):
        (tmp_path / f"room{n}_방{n}").mkdir()
    listing = tmp_path / "list.csv"
    listing.write_text("방 ID,백업 파일명\n" + "".join(f"room{n},a{n}.bin\n" for n in range(7)), encoding="utf-8-sig")
    with pytest.raises(CleanupError) as err:
        asyncio.run(run_cleanup_list(None, tmp_path, listing, Policy(cleanup_allow={"room0"}), ("FILE",), 0, None, log=quiet))
    text = str(err.value)
    assert all(f"room{n}  파일 1개  방{n}" in text for n in range(1, 7)) and "room0  파일" not in text
    assert "(6개, 목록 전체 7개 중 허용 1개)" in text
