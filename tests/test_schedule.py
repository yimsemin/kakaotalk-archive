"""예약 실행: 언제 시작하고 언제 기다리거나 건너뛰는지."""
from datetime import datetime, timedelta

import pytest

from kakaotalk_archive.config import load_policy, save_schedule
from kakaotalk_archive.dashboard import Dashboard
from kakaotalk_archive.features import FeatureError
from kakaotalk_archive.schedule import FAILED, MISSED, STARTED, Scheduler

SAVED = datetime(2026, 12, 22, 12, 0)
DUE = datetime(2026, 12, 23, 3, 0)


@pytest.fixture
def scheduler(tmp_path):
    made = Scheduler(tmp_path)
    made.idle, made.locked = lambda: 3600, lambda: False
    made.skip_past("03:00", SAVED)
    return made


def test_starts_once_at_the_time_and_not_before(scheduler):
    started = []
    for now in (SAVED, DUE - timedelta(minutes=1), DUE, DUE + timedelta(minutes=1)):
        scheduler.tick("03:00", now, False, lambda: started.append(1))
    assert started == [1] and scheduler.state()["result"] == STARTED
    assert scheduler.next_run("03:00", DUE + timedelta(minutes=1)) == DUE + timedelta(days=1)


@pytest.mark.parametrize("busy, locked, idle", [(True, False, 3600), (False, True, 3600), (False, False, 30)])
def test_waits_while_the_pc_is_in_use_then_skips_that_day(scheduler, busy, locked, idle):
    scheduler.idle, scheduler.locked = lambda: idle, lambda: locked
    scheduler.tick("03:00", DUE, busy, lambda: pytest.fail("시작하면 안 된다"))
    assert scheduler.waiting and not scheduler.state()["result"]
    scheduler.tick("03:00", DUE + timedelta(hours=2, minutes=1), busy, lambda: pytest.fail("늦게 시작하면 안 된다"))
    assert scheduler.state()["result"] == MISSED


def test_a_start_that_fails_is_recorded_and_not_retried(scheduler):
    calls = []

    def start():
        calls.append(1)
        raise ValueError("대상이 없음")

    scheduler.tick("03:00", DUE, False, start)
    scheduler.tick("03:00", DUE + timedelta(seconds=30), False, start)
    assert calls == [1] and scheduler.state()["result"] == FAILED and scheduler.state()["message"] == "대상이 없음"


def test_saving_needs_confirmation_and_the_scheduled_job_skips_unread_rooms(tmp_path):
    config = tmp_path / "config.toml"
    dash = Dashboard(tmp_path, config)
    dash.scheduler = Scheduler(tmp_path)
    dash.scheduler.idle, dash.scheduler.locked = lambda: 3600, lambda: False
    body = {"time": "03:00", "readUnread": False}
    for bad in (body, {**body, "time": "25:00", "confirmed": True}, {**body, "time": 3}):
        with pytest.raises(FeatureError):
            dash.change_schedule(bad)
    dash.change_schedule({**body, "confirmed": True})
    assert (load_policy(config).schedule_time, load_policy(config).schedule_read_unread) == ("03:00", False)
    started = []
    dash.runner.start = lambda feature, title, command, *rest: started.append(command)
    for _ in range(2):
        dash.tick_schedule(datetime.combine((datetime.now() + timedelta(days=1)).date(), DUE.time()))
    assert len(started) == 1 and "run" in started[0] and "--read-unread" not in started[0]
    dash.change_schedule({"time": "", "readUnread": False})  # 끄기는 확인이 필요 없다
    assert dash.schedule_view()["next"] is None


def test_schedule_setting_keeps_other_settings(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("[walk]\npinned_rows = 2  # 고정\n", encoding="utf-8")
    save_schedule(config, "23:30", True)
    save_schedule(config, "01:00", False)
    policy = load_policy(config)
    assert (policy.pinned_rows, policy.schedule_time, policy.schedule_read_unread) == (2, "01:00", False)
    assert "# 고정" in config.read_text(encoding="utf-8")
