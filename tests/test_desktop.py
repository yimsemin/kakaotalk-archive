"""분리 데스크톱 연결 전 판정. 창과 연결은 Windows 원격 데스크톱 컨트롤이 필요해 여기서 시험하지 않는다."""
import pytest

from kakaotalk_archive.desktop import NO_SESSION, preflight


@pytest.mark.parametrize("enabled, child, remote, mine, action", [
    (True, NO_SESSION, False, False, "new"),
    (True, 3, False, True, "resume"),
    (True, 3, False, False, "stop"),  # 다른 프로그램이 쓰는 세션에는 연결하지도, 로그아웃하지도 않는다
    (False, NO_SESSION, False, False, "stop"),
    (True, NO_SESSION, True, False, "stop"),
])
def test_preflight(enabled, child, remote, mine, action):
    assert preflight(enabled, child, remote, mine)[0] == action


from datetime import datetime, timedelta

from kakaotalk_archive.desktop import job_arguments, job_result


def test_job_arguments_accept_run_options_and_reject_shell_text():
    assert job_arguments(["--", "--read-unread", "--since", "2026-01-01", "--yes"]) == ["--read-unread", "--since", "2026-01-01"]
    for bad in (["--limit", "1&calc"], ["--inside-desktop"], ["a b"]):
        with pytest.raises(ValueError):
            job_arguments(bad)


def test_job_result_ignores_records_before_the_job_started():
    since = datetime.now().astimezone()
    old = {"command": "run", "state": "finished", "exitCode": 0, "startedAt": (since - timedelta(hours=1)).isoformat()}
    new = {"command": "run", "state": "running", "startedAt": (since + timedelta(seconds=5)).isoformat()}
    assert job_result(old, since) == ("none", None)
    assert job_result({**new, "command": "download"}, since) == ("none", None)
    assert job_result(new, since) == ("running", None)
    assert job_result({**new, "state": "finished", "exitCode": 3}, since) == ("finished", 3)
    assert job_result({}, since) == ("none", None)


def test_disabled_child_sessions_show_how_to_enable_them():
    message = preflight(False, NO_SESSION, False, False)[1]
    assert "관리자 권한" in message and "WTSEnableChildSessions($true)" in message


def test_login_failure_tells_a_locked_account_from_a_wrong_password_and_a_closed_window():
    from kakaotalk_archive.desktop import login_failure

    assert "잠겼습니다" in login_failure(3335)
    assert "암호가 맞지 않아" in login_failure(0x807)
    assert "창이 닫혔습니다" in login_failure(0)
