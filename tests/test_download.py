import hashlib
import json

import pytest

from kakaotalk_archive.download import AuthError, download_room, fetch_with_retry, pending
from kakaotalk_archive.matcher import CloudRoom
from kakaotalk_archive.naming import attachment_name


class Resp:
    def __init__(self, status, data=b"", length=None):
        self.status, self._data = status, data
        self.headers = {} if length is None else {"content-length": str(length)}

    def body(self):
        return self._data


def seq(*responses):
    it = iter(responses)

    def get(url):
        r = next(it)
        if isinstance(r, Exception):
            raise r
        return r

    return get


def test_attachment_name_is_stable_and_safe():
    name = attachment_name(1700000000000, "42", 'a/b:c .pdf', "pdf")
    assert name.endswith("_42_a_b_c.pdf") and "/" not in name and ":" not in name
    assert attachment_name(1700000000000, "42", 'a/b:c .pdf', "pdf") == name
    assert attachment_name(1700000000000, "7", None, "png").endswith("_7.png")
    assert attachment_name("1700000000000", "42", 'a/b:c .pdf', "pdf") == name  # 실제 API는 createdAt을 문자열로 준다


def test_fetch_retries_server_errors_but_stops_on_auth_and_404():
    waits = []
    assert fetch_with_retry(seq(Resp(503), RuntimeError("net"), Resp(200, b"ok")), "u", waits.append) == b"ok"
    assert waits == [2, 5]
    with pytest.raises(AuthError):
        fetch_with_retry(seq(Resp(403)), "u", waits.append)
    calls = []
    with pytest.raises(RuntimeError):
        fetch_with_retry(lambda url: calls.append(1) or Resp(404), "u", waits.append)
    assert len(calls) == 1  # 404는 재시도하지 않는다


def item(i, data=b"abc", name="f.txt"):
    return {"id": str(i), "createdAt": "1700000000000", "originalFileName": name, "extension": "txt",
            "size": str(len(data)), "url": f"https://x/{i}", "contentType": "FILE", "mimeType": None}


def test_download_room_saves_verifies_and_resumes(tmp_path):
    room = CloudRoom("rid", "방", "MultiChat", frozenset())
    data = {"https://x/1": b"hello", "https://x/2": b"world!"}
    get = lambda url: Resp(200, data[url])  # noqa: E731
    items = [item(1, b"hello"), item(2, b"world!", "g.txt")]

    s = download_room(get, tmp_path, room, "FILE", items, log=lambda *_: None)
    assert (s.downloaded, s.skipped, s.failed) == (2, 0, [])
    folder = tmp_path / "rid_방"
    index = json.loads((folder / "attachments.json").read_text(encoding="utf-8"))["files"]
    rec = index["1"]
    assert (folder / "files" / rec["name"]).read_bytes() == b"hello"
    assert rec["sha256"] == hashlib.sha256(b"hello").hexdigest()

    again = download_room(lambda url: pytest.fail("다시 받으면 안 됨"), tmp_path, room, "FILE", items, log=lambda *_: None)
    assert (again.downloaded, again.skipped) == (0, 2)

    (folder / "files" / rec["name"]).unlink()  # 파일이 사라지면 다시 받는다
    assert [i["id"] for i in pending(items, index, folder / "files")] == ["1"]


def test_size_differing_from_metadata_is_saved_and_flagged(tmp_path):
    room = CloudRoom("rid", "방", "MultiChat", frozenset())
    s = download_room(lambda url: Resp(200, b"short", 5), tmp_path, room, "MEDIA", [item(1, b"longer data")], log=lambda *_: None)
    assert (s.downloaded, s.size_differs, s.failed) == (1, 1, [])
    rec = json.loads((tmp_path / "rid_방" / "attachments.json").read_text(encoding="utf-8"))["media"]["1"]
    assert rec["size"] == 5 and rec["expectedSize"] == 11


def test_truncated_transfer_is_retried_then_fails_without_saving(tmp_path, monkeypatch):
    monkeypatch.setattr("kakaotalk_archive.download.RETRY_WAITS", (0, 0, 0))
    room = CloudRoom("rid", "방", "MultiChat", frozenset())
    s = download_room(lambda url: Resp(200, b"abc", 10), tmp_path, room, "FILE", [item(1)], log=lambda *_: None)
    assert s.downloaded == 0 and "잘림" in s.failed[0]
    assert not list((tmp_path / "rid_방" / "files").iterdir())


def test_dry_run_counts_without_writing(tmp_path):
    room = CloudRoom("rid", "방", "MultiChat", frozenset())
    s = download_room(lambda url: pytest.fail("받으면 안 됨"), tmp_path, room, "FILE", [item(1, b"12345")], dry_run=True)
    assert (s.downloaded, s.bytes) == (1, 5) and not (tmp_path / "rid_방" / "files").exists()
