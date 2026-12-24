import json
from datetime import datetime

from kakaotalk_archive import cli
from kakaotalk_archive.search import search

DAY = "--------------- 2026년 {}월 {}일 월요일 ---------------\n"


def room(root, room_id, title, months):
    d = root / f"{room_id}_{title}"
    (d / "messages").mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps({"id": room_id, "title": title}), encoding="utf-8")
    for month, text in months.items():
        (d / "messages" / f"{month}.txt").write_text(text, encoding="utf-8")


def sample(root):
    room(root, "a", "여행 모임", {"2026-03": DAY.format(3, 2) + "[철수] [오후 1:05] 제주 숙소\nABC 호텔\n[영희] [오후 1:06] 좋아요\n",
                              "2026-04": DAY.format(4, 6) + "[영희] [오전 9:00] 제주 항공권\n"})
    room(root, "b", "회사", {"2026-04": DAY.format(4, 7) + "[철수] [오전 9:00] 제주 출장\n"})


def test_search_finds_messages_newest_first_and_needs_every_word_in_one_message(tmp_path):
    sample(tmp_path)
    assert [h.text for h in search(tmp_path, ["제주"])] == ["제주 출장", "제주 항공권", "제주 숙소\nABC 호텔"]
    hit, = search(tmp_path, ["제주", "abc"])  # 이어진 줄과 대소문자
    assert (hit.at, hit.title, hit.sender, hit.path.name) == (datetime(2026, 3, 2, 13, 5), "여행 모임", "철수", "2026-03.txt")
    assert search(tmp_path, ["숙소", "좋아요"]) == []  # 서로 다른 메시지에 있는 낱말


def test_search_filters_by_room_sender_and_inclusive_dates(tmp_path):
    sample(tmp_path)
    assert {h.title for h in search(tmp_path, ["제주"], room="여행")} == {"여행 모임"}
    assert [h.title for h in search(tmp_path, ["제주"], room="b")] == ["회사"]
    assert [h.text for h in search(tmp_path, ["제주"], sender="영희")] == ["제주 항공권"]
    day = datetime(2026, 4, 6)
    assert [h.text for h in search(tmp_path, ["제주"], since=day, until=day)] == ["제주 항공권"]


def test_search_command_limits_output_and_reports_no_result(tmp_path, capsys):
    sample(tmp_path)
    assert cli.main(["--archive", str(tmp_path), "search", "제주", "--limit", "1"]) == 0
    out = capsys.readouterr().out
    assert "3개 중 최근 1개" in out and "제주 출장" in out and "제주 항공권" not in out
    assert cli.main(["--archive", str(tmp_path), "search", "없는말"]) == 0
    assert "찾은 메시지가 없습니다" in capsys.readouterr().out
