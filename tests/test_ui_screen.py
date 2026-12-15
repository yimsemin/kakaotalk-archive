"""카카오톡 없이 합성 화면 이미지와 가짜 창으로 화면 읽기 함수(선택 띠·안읽음 배지·지문), 내보내기 결과 집계, 가린 창 클릭 차단을 시험한다."""
import contextlib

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


def test_screen_captured_at_125_percent_reads_like_100_percent():
    """배율이 125%이면 이미지가 1.25배 크게 찍힌다. 100% 크기로 줄이면 선택 띠·안읽음 배지를 같은 코드로 읽는다."""
    band = (200, 269)
    big = screen(band, badge_at=210).resize((round(W * 1.25), round(H * 1.25)), Image.NEAREST)
    img = ui._to_baseline(big, 1.25)
    assert img.size == (W, H)
    found = ui._selected_band(img)
    assert found is not None and abs(found[0] - band[0]) <= 1 and abs(found[1] - band[1]) <= 1
    assert ui._is_unread(img, found)
    plain = ui._to_baseline(screen(band).resize((round(W * 1.25), round(H * 1.25)), Image.NEAREST), 1.25)
    assert not ui._is_unread(plain, ui._selected_band(plain))
    assert ui._to_baseline(screen(band), 1) is not None  # 100%는 그대로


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


class FakeMain:
    handle = 1

    def __init__(self):
        self.focused = 0

    def process_id(self):
        return 10

    def rectangle(self):
        return type("Rect", (), {"left": 0, "top": 0})()

    def set_focus(self):
        self.focused += 1


@pytest.fixture
def clicks(monkeypatch):
    done = []
    monkeypatch.setattr(ui.mouse, "click", lambda coords: done.append(coords))
    monkeypatch.setattr(ui.time, "sleep", lambda _: None)
    return done


@pytest.mark.parametrize("window", [(2, 20, "Chrome_WidgetWin_1"), (3, 10, ui.ROOM_CLASS), (None, 0, "")])
def test_click_is_refused_when_another_window_covers_the_point(monkeypatch, clicks, window):
    """다른 프로그램, 카카오톡 방 창, 화면 밖은 누르지 않는다."""
    monkeypatch.setattr(ui, "_window_at", lambda _: window)
    main = FakeMain()
    with pytest.raises(ui.UiError, match="가려져"):
        ui._click(main, (10, 10))
    assert clicks == [] and main.focused == 1


def test_click_goes_through_after_bringing_the_window_forward(monkeypatch, clicks):
    main = FakeMain()
    monkeypatch.setattr(ui, "_window_at", lambda _: (main.handle, 10, ui.ROOM_CLASS) if main.focused else (2, 20, "Other"))
    ui._click(main, (10, 10))
    assert clicks == [(10, 10)]


def test_click_ignores_kakaotalk_tooltip_windows(monkeypatch, clicks):
    monkeypatch.setattr(ui, "_window_at", lambda _: (4, 10, "tooltips_class32"))
    ui._click(FakeMain(), (10, 10))
    assert clicks == [(10, 10)]


def test_missing_selection_is_read_again_before_giving_up(monkeypatch):
    reads = iter([ui.Selection(None, None, None), ui.Selection(None, (200, 269), "row")])
    monkeypatch.setattr(ui, "_recover", lambda main: None)
    monkeypatch.setattr(ui, "_read_selection", lambda main: next(reads))
    monkeypatch.setattr(ui.time, "sleep", lambda seconds: None)
    assert ui._find_selection_again(None).fp == "row"
    monkeypatch.setattr(ui, "_read_selection", lambda main: ui.Selection(None, None, None))
    assert ui._find_selection_again(None) is None


def test_walk_returns_its_result_when_kakaotalk_disappears(monkeypatch, tmp_path):
    """카카오톡이 도중에 종료돼도 그때까지의 결과를 돌려줘야 보관 안내를 할 수 있다."""
    main = type("Main", (), {"handle": 0})()

    def gone(main):
        raise OSError("창이 사라짐")

    monkeypatch.setattr(ui, "_kakaotalk_window", lambda inbox, log: contextlib.nullcontext(main))
    for name in ("_prepare_list", "_go_top", "_park_mouse"):
        monkeypatch.setattr(ui, name, lambda *args: None)
    monkeypatch.setattr(ui, "_read_selection", gone)
    result = ui.walk_and_export(tmp_path, log=lambda text: None)
    assert "카카오톡이 종료됨" in result.aborted and not result.finished


@pytest.mark.parametrize("bands, presses", [([(200, 269)], 0), ([None, (200, 269)], 1)])
def test_down_is_pressed_again_only_when_the_band_stays_missing(monkeypatch, bands, presses):
    """늦게 그려진 것뿐이면 누르지 않는다(누르면 방 하나를 건너뛴다)."""
    reads = iter([ui.Selection(None, band, None) for band in bands])
    keys = []
    monkeypatch.setattr(ui, "_read_selection", lambda main: next(reads))
    monkeypatch.setattr(ui.keyboard, "send_keys", keys.append)
    monkeypatch.setattr(ui.time, "sleep", lambda seconds: None)
    assert ui._step_past_blank(None, lambda text: None, False, 45).band == (200, 269)
    assert keys == ["{DOWN}"] * presses
