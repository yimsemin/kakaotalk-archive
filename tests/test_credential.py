"""저장한 암호의 왕복과, 틀린 암호를 지우는 규칙. 실제 저장은 시험용 이름에만 하고 지운다."""
import sys
import uuid

import pytest

from kakaotalk_archive import credential, desktop

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows 자격 증명 관리자")


@windows_only
def test_save_load_delete():
    target = f"kakaotalk-archive/test-{uuid.uuid4().hex}"
    try:
        assert credential.load(target) is None
        credential.save(r"PC\시험", "시험 암호 !@#", target)
        assert credential.load(target) == (r"PC\시험", "시험 암호 !@#")
    finally:
        credential.delete(target)
    assert credential.load(target) is None
    credential.delete(target)  # 없는 것을 지워도 된다


@pytest.mark.parametrize("used_saved, logged_in, error, deleted", [
    (True, False, -1073741715, True),
    (True, False, -2, False),  # 로그온이 이어지는 알림
    (False, False, -1073741715, False),  # 직접 입력한 암호가 틀려도 저장한 것은 두고 본다
    (True, True, 0, False),
])
def test_wrong_saved_password_is_deleted(monkeypatch, tmp_path, used_saved, logged_in, error, deleted):
    calls = []
    monkeypatch.setattr(desktop.credential, "delete", lambda: calls.append("delete"))
    monkeypatch.setattr(desktop, "LOG_DIR", tmp_path)
    events = desktop._Events(control=None, hwnd=0)
    events.used_saved, events.logged_in = used_saved, logged_in
    events.OnLogonError(None, error)
    assert bool(calls) == deleted


@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("resume", [False, True])
def test_confirm_screens_show_password_choice(monkeypatch, capsys, saved, resume):
    monkeypatch.setattr(desktop, "_key", lambda choices: "p" if "p" in choices else "enter")
    assert desktop._confirm_start(resume, saved) == "p"
    assert desktop._confirm_job(resume, ["--limit", "3"], saved) == "p"
    shown = capsys.readouterr().out
    assert shown.count("[P] 저장한 Windows 암호 지우기") == (2 if saved else 0)
    assert shown.count("[P] Windows 암호를 저장해") == (0 if saved else 2)
