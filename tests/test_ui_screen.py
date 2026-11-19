"""카카오톡 없이 합성 화면 이미지로 화면 읽기 함수(선택 띠·안읽음 배지·지문)와 내보내기 결과 집계를 시험한다."""
import pytest

pytest.importorskip("pywinauto")
from PIL import Image, ImageDraw  # noqa: E402

from kakaotalk_archive import ui  # noqa: E402

W, H = 392, 800
GRAY, ORANGE = (235, 235, 235), (240, 90, 50)


def screen(*bands, badge_at=None):
    """흰 목록 화면. bands는 선택 띠처럼 칠할 (위, 아래) y, badge_at은 안읽음 배지 점의 y."""
    img = Image.new("RGB", (W, H), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    for top, bottom in bands:
        draw.rectangle((66, top, W - 5, bottom), fill=GRAY)
    if badge_at is not None:
        draw.ellipse((W - 40, badge_at, W - 30, badge_at + 10), fill=ORANGE)
    return img


def test_selected_band_is_the_first_gray_stretch_at_the_right_edge():
    assert ui._selected_band(screen((200, 239))) == (200, 239)
    assert ui._selected_band(screen((300, 339), (200, 239))) == (200, 239)  # 첫 연속 구간만
    assert ui._selected_band(screen()) is None


def test_thin_gray_lines_are_not_a_selected_band():
    """안읽음 탭이 비면 화면 아래 광고 영역의 경계선(회색 1px)만 남는다. 이것을 선택 띠로 읽으면 빈 탭에서 방을 계속 열려고 시도한다."""
    assert ui._selected_band(screen((793, 793))) is None
    assert ui._selected_band(screen((793, 793), (200, 269))) == (200, 269)  # 진짜 띠(약 70px)는 그대로


def test_unread_badge_is_found_only_inside_the_selected_band():
    band = (200, 239)
    assert ui._is_unread(screen(band, badge_at=210), band)
    assert not ui._is_unread(screen(band), band)
    assert not ui._is_unread(screen(band, badge_at=400), band)  # 다른 행의 배지


def test_fingerprint_changes_with_the_row_content_not_its_position():
    a = screen((200, 239), badge_at=210)
    same_row_elsewhere = screen((300, 339), badge_at=310)
    other = screen((200, 239))
    fp = lambda img, band: ui._fingerprint(img, band)  # noqa: E731
    assert fp(a, (200, 239)) == fp(same_row_elsewhere, (300, 339))
    assert fp(a, (200, 239)) != fp(other, (200, 239))


def test_export_failures_are_counted_by_kind_and_the_unopened_cause_is_logged():
    result, log = ui.WalkResult(), []
    result.record_failure("방", "", "목록 3번째 행", log.append)  # 방은 열었지만 저장하지 못함
    result.record_failure("", "방 창 0개 열려 있음", "목록 4번째 행", log.append)  # 방 창이 열리지 않음(이름을 알 수 없음)
    assert (result.export_failures, result.unopened, result.failures) == (["방"], 1, 2)
    assert "방 창 0개 열려 있음" in log[-1]
