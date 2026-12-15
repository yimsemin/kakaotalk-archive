"""분리 데스크톱 연결 전 판정. 창과 연결은 Windows 원격 데스크톱 컨트롤이 필요해 여기서 시험하지 않는다."""
import pytest

from kakaotalk_archive.desktop import NO_SESSION, preflight


@pytest.mark.parametrize("enabled, child, remote, action", [
    (True, NO_SESSION, False, "ok"),
    (True, 3, False, "ask"),  # 다른 프로그램이 쓰는 세션을 묻지 않고 가져오지 않는다
    (False, NO_SESSION, False, "stop"),
    (True, NO_SESSION, True, "stop"),
])
def test_preflight(enabled, child, remote, action):
    assert preflight(enabled, child, remote)[0] == action
