from datetime import datetime, timedelta

from kakaotalk_archive.parser import clock_to_hm, newest_message_time, newest_message_time_of_file
from kakaotalk_archive.walk_policy import (
    CONSECUTIVE,
    MARGIN,
    UNREAD_LOOKBACK,
    StopRule,
    covered_through,
    decide_stop_before,
    load_state,
    record_pass,
    record_unread_read,
    walk_baseline,
)

T = datetime(2026, 11, 10, 10, 0)


def test_clock_conversion():
    assert clock_to_hm("오전 9:05") == (9, 5)
    assert clock_to_hm("오후 12:30") == (12, 30)
    assert clock_to_hm("오전 12:05") == (0, 5)
    assert clock_to_hm("오후 1:00") == (13, 0)


SEP_A = "--------------- 2026년 11월 9일 월요일 ---------------"
SEP_B = "--------------- 2026년 11월 10일 화요일 ---------------"


def test_newest_message_time_uses_last_message_even_with_trailing_system_lines():
    text = f"{SEP_A}\n[a] [오후 11:00] 어제 마지막\n{SEP_B}\n[a] [오전 9:05] 첫\n[b] [오후 1:30] 마지막\n입장 알림 줄\n"
    assert newest_message_time(text) == datetime(2026, 11, 10, 13, 30)


def test_newest_message_time_skips_last_day_without_messages_and_handles_empty():
    text = f"{SEP_A}\n[a] [오전 8:00] 있음\n{SEP_B}\n시스템 줄만 있음\n"
    assert newest_message_time(text) == datetime(2026, 11, 9, 8, 0)
    assert newest_message_time("") is None
    assert newest_message_time("[a] [오전 8:00] 구분선 없음", require_separator=True) is None


def test_newest_message_time_of_file_reads_only_the_tail_but_grows_when_needed(tmp_path):
    big = tmp_path / "big.txt"
    filler = "[a] [오전 1:00] " + "x" * 200 + "\n"
    big.write_text(f"{SEP_A}\n[a] [오후 3:15] 이른 메시지\n{SEP_B}\n" + filler * 2000 + "[b] [오후 4:40] 끝\n", encoding="utf-8")
    assert newest_message_time_of_file(big) == datetime(2026, 11, 10, 16, 40)
    # 마지막 날 구분선이 끝부분 창 밖에 있어도(한 날이 아주 긴 경우) 창을 키워 찾는다
    huge = tmp_path / "huge.txt"
    huge.write_text(f"{SEP_B}\n" + filler * 2000 + "[b] [오후 4:41] 끝\n", encoding="utf-8")
    assert newest_message_time_of_file(huge) == datetime(2026, 11, 10, 16, 41)


def test_decide_stop_before():
    assert decide_stop_before(True, None, T) is None  # 전체 백업은 끝까지
    assert decide_stop_before(False, None, None) is None  # 첫 순회는 끝까지
    assert decide_stop_before(False, None, T) == T - MARGIN
    since = datetime(2026, 1, 1)
    assert decide_stop_before(False, since, T) == since  # 기간 지정이 기준 시각보다 우선
    assert decide_stop_before(True, since, T) is None  # 전체 백업이 가장 우선


def test_stop_rule_needs_consecutive_old_rooms_and_resets_on_new_ones():
    rule = StopRule(T)
    old, new = T - timedelta(hours=1), T + timedelta(hours=1)
    assert [rule.observe(i, old) for i in (1, 2)] == [False, False]
    assert rule.observe(3, new) is False and rule.unchanged == 0  # 새 메시지가 있는 방이 나오면 처음부터 센다
    assert [rule.observe(i, old) for i in range(4, 4 + CONSECUTIVE)] == [False] * (CONSECUTIVE - 1) + [True]


def test_stop_rule_ignores_pinned_rows_and_unknown_times_and_full_mode():
    rule = StopRule(T, skip_top=2)
    old = T - timedelta(days=30)
    assert [rule.observe(i, old) for i in (1, 2)] == [False, False] and rule.unchanged == 0  # 고정 방은 세지 않는다
    assert rule.observe(3, None) is False and rule.unchanged == 0
    assert all(StopRule(None).observe(i, old) is False for i in range(1, 20))  # 끝까지 가는 모드


def test_record_pass_updates_only_for_completed_and_deep_enough_passes(tmp_path):
    start = datetime(2026, 11, 12, 12, 0)
    assert record_pass(tmp_path, start, completed=False, full=False, since=None) is False
    assert not (tmp_path / "walk_state.json").exists()
    assert record_pass(tmp_path, start, completed=True, full=False, since=None) is True
    assert covered_through(load_state(tmp_path)) == start

    later = datetime(2026, 11, 13, 12, 0)
    shallow = datetime(2026, 11, 12, 18, 0)  # 기준 시각보다 얕게 내려간 기간 지정은 기준 시각을 옮기지 못한다
    assert record_pass(tmp_path, later, completed=True, full=False, since=shallow) is False
    assert covered_through(load_state(tmp_path)) == start
    deep = datetime(2026, 11, 1)
    assert record_pass(tmp_path, later, completed=True, full=False, since=deep) is True
    assert covered_through(load_state(tmp_path)) == later


def test_skipped_unread_rooms_keep_the_next_walk_deep_until_a_walk_skips_none(tmp_path):
    first, second, third = (datetime(2026, 11, day, 12, 0) for day in (12, 13, 14))
    record_pass(tmp_path, first, True, False, None)

    def walk(at, skipped):
        base = walk_baseline(load_state(tmp_path), at)
        record_pass(tmp_path, at, True, False, None, decide_stop_before(False, None, base), skipped)
        return base

    assert walk(second, True) == first
    assert covered_through(load_state(tmp_path)) == second  # 마지막으로 확인한 시각은 그대로 앞으로 간다
    assert walk(third, True) == first  # 건너뛴 방을 그 사이 읽었을 수 있어 건너뛰기 전까지 내려간다
    assert walk(third, False) == first
    assert walk_baseline(load_state(tmp_path), third) == third


def test_skipped_unread_lookback_is_capped_and_a_shallow_walk_does_not_clear_it(tmp_path):
    start = datetime(2026, 11, 12, 12, 0)
    record_pass(tmp_path, start, True, True, None, None, True)  # 첫 순회에서 건너뜀
    assert walk_baseline(load_state(tmp_path), start) == start - UNREAD_LOOKBACK
    later = start + timedelta(days=100)
    assert walk_baseline(load_state(tmp_path), later) == start  # 기준 시각이 더 오래됐으면 그대로
    record_unread_read(tmp_path, start, start - timedelta(days=1))
    assert walk_baseline(load_state(tmp_path), start) == start - UNREAD_LOOKBACK
    record_unread_read(tmp_path, start, None)
    assert walk_baseline(load_state(tmp_path), start) == start


def test_failure_streak_aborts_only_on_consecutive_failures():
    from kakaotalk_archive.walk_policy import FAILURE_LIMIT, FailureStreak

    streak = FailureStreak()
    for _ in range(FAILURE_LIMIT - 1):
        assert streak.update(False) == ""
    assert streak.update(True) == ""  # 성공하면 처음부터 센다
    assert [streak.update(False) for _ in range(FAILURE_LIMIT)][-1] != ""
