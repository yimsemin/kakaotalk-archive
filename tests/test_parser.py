from kakaotalk_archive.parser import merge, parse_export, render_months
from tests.samples import BODY, HEAD, JOIN, SEP1, SEP2


def test_parse_structure():
    ex = parse_export(HEAD + BODY)
    assert ex.title == "철수" and ex.saved_at == "2024-03-01 10:00:00"
    assert list(ex.days) == ["2024-01-02", "2024-02-03"]
    msgs = ex.days["2024-01-02"].messages
    assert msgs[1].lines == ("여러 줄", "둘째 줄")
    assert len(msgs) == 3
    assert ex.attachment_names == {"a.pdf"}


def test_system_line_is_continuation_of_previous_message():
    # 헤더 형식이 아닌 줄은 앞 메시지의 이어진 줄로 읽는다(여러 줄 메시지와 구분할 수 없음)
    ex = parse_export(BODY)
    msgs = ex.days["2024-01-02"].messages
    assert msgs[2].lines == ("파일: a.pdf", "영희님이 들어왔습니다.")


def test_fake_separator_without_weekday_is_body():
    ex = parse_export(f"{SEP1}\n[a] [오전 9:00] x\n--------------- 2024년 1월 3일 ---------------\n")
    assert list(ex.days) == ["2024-01-02"]


def test_render_roundtrip():
    ex = parse_export(HEAD + BODY)
    text = "".join(render_months(ex).values())
    assert text == BODY
    assert parse_export(text).days["2024-01-02"].messages == ex.days["2024-01-02"].messages


def test_merge_keeps_both_sides_and_is_idempotent():
    old = parse_export(f"{SEP1}\n[a] [오전 9:00] 하나\n[a] [오전 9:01] 둘\n")
    new = parse_export(f"{SEP1}\n[a] [오전 9:01] 둘\n[a] [오전 9:02] 셋\n{SEP2}\n[a] [오전 8:00] 다음날\n")
    merged = merge(old, new)
    assert [m.lines[0] for m in merged.days["2024-01-02"].messages] == ["하나", "둘", "셋"]
    assert merged.message_count == 4
    assert merge(merged, new).message_count == 4


def test_merge_keeps_duplicate_identical_messages():
    one = parse_export(f"{SEP1}\n[a] [오전 9:00] ㅋ\n[a] [오전 9:00] ㅋ\n")
    assert merge(one, one).message_count == 2


def test_local_id_ignores_join_lines_at_day_start():
    a = parse_export(HEAD + JOIN + "[철수] [오전 9:05] 하나\n")
    b = parse_export(HEAD + JOIN + "[민수] [오전 9:07] 둘\n")
    assert a.local_id != b.local_id  # 입장 줄이 같아도 첫 메시지가 다르면 다른 방
    assert a.local_id != a.id_with_system_lines


def test_merge_ignores_blank_line_added_to_the_last_message_of_a_day():
    day1 = "--------------- 2024년 1월 2일 화요일 ---------------\n[철수] [오전 9:05] 하나\n"
    day2 = "\n--------------- 2024년 1월 3일 수요일 ---------------\n[철수] [오전 9:05] 둘\n"
    merged = merge(parse_export(day1), parse_export(day1 + day2))
    assert merged.message_count == 2
    assert merge(merged, parse_export(day1)).message_count == 2
