import asyncio
import hashlib

import pytest

from kakaotalk_archive import cleanup
from kakaotalk_archive.cleanup import CleanupError, build_plan, run_cleanup, trash_body, trash_candidates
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
