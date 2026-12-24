import sys
import threading

import pytest

from kakaotalk_archive import jsonio


@pytest.mark.skipif(sys.platform != "win32", reason="읽는 중인 파일의 바꿔치기를 막는 것은 Windows뿐이다")
def test_write_waits_for_a_reader_and_gives_up_when_it_stays_open(tmp_path, monkeypatch):
    path = tmp_path / "attachments.json"
    jsonio.write_text(path, "old")
    reader = open(path, encoding="utf-8")
    threading.Timer(0.2, reader.close).start()
    jsonio.write_text(path, "new")
    assert path.read_text(encoding="utf-8") == "new"

    monkeypatch.setattr(jsonio, "REPLACE_WAIT", 0.1)
    with open(path, encoding="utf-8"), pytest.raises(PermissionError):
        jsonio.write_text(path, "never")
    assert path.read_text(encoding="utf-8") == "new"
