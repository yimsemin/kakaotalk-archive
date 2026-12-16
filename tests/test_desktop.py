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
