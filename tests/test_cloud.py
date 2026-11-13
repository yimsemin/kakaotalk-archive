import asyncio
import json
from contextlib import asynccontextmanager

from kakaotalk_archive import cloud
from kakaotalk_archive.config import Policy
from kakaotalk_archive.download import _select_targets

CHAT = {"hashedChatId": "a", "chatId": "c1", "title": "방", "chatType": "MultiChat", "count": 1, "joined": True}


class FakePage:
    """톡클라우드 페이지의 evaluate만 흉내 낸다. calls에 (스크립트 종류, 인자)가 쌓인다."""

    def __init__(self):
        self.calls = []

    async def evaluate(self, js, arg=None):
        if js == cloud.JS_GET:
            self.calls.append(("get", arg))
            return {"status": 200, "body": {"items": [CHAT]}}
        self.calls.append(("items", arg))
        return {"status": 200, "items": [{"originalFileName": "b.pdf"}, {"originalFileName": None}, {"originalFileName": "a.pdf"}]}


def test_snapshot_collects_rooms_and_sorted_file_names(tmp_path, monkeypatch):
    page = FakePage()

    @asynccontextmanager
    async def fake_session(profile, headed=False, log=print):
        yield None, page

    monkeypatch.setattr(cloud, "open_session", fake_session)
    out = tmp_path / "snap.json"
    snapshot = asyncio.run(cloud.collect_snapshot(tmp_path, out, log=lambda *_: None))
    assert snapshot == json.loads(out.read_text(encoding="utf-8"))
    assert snapshot["complete"] is True
    assert snapshot["rooms"] == [{"hashedChatId": "a", "title": "방", "chatType": "MultiChat", "files": ["a.pdf", "b.pdf"]}]
    kinds = [c[0] for c in page.calls]
    assert kinds == ["get", "get", "items"]  # FILE·MEDIA 방 목록 후 파일 방 하나의 항목 조회
    _, (api, vertical, chat_id, joined, size, pause, direction, known) = page.calls[2]
    assert (vertical, chat_id, joined, direction, known) == ("FILE", "c1", True, "ASC", None)


def test_select_targets_filters_by_type_room_policy_and_limit():
    rooms = [dict(CHAT, hashedChatId=f"r{i}") for i in range(4)] + [dict(CHAT, hashedChatId="open", chatType="OpenChat")]
    lists = {"FILE": {"items": rooms}, "MEDIA": {"items": rooms[:1]}}
    assert [(k, r["hashedChatId"]) for k, r in _select_targets(lists, None, Policy(exclude={"r1"}), None)] == [
        ("FILE", "r0"), ("FILE", "r2"), ("FILE", "r3"), ("MEDIA", "r0")]  # 오픈채팅과 제외한 방은 빠진다
    assert [r["hashedChatId"] for _, r in _select_targets(lists, {"r2", "r3"}, Policy(), 1)] == ["r2"]
