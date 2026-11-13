from kakaotalk_archive.cloud import parse_rooms
from kakaotalk_archive.matcher import CloudRoom, match_room


def room(i, title, files=(), t="MultiChat"):
    return CloudRoom(i, title, t, frozenset(files))


def test_match_by_files_separates_same_title():
    cloud = [room("1", "모임", ["a"]), room("2", "모임", ["b", "c"])]
    assert match_room("모임", {"b"}, cloud, 2).room.id == "2"
    assert match_room("모임", {"a", "b"}, cloud, 2).room is None  # 겹침이 같으면 구분 불가
    assert match_room("모임", set(), cloud, 2).room is None


def test_match_unique_title_without_files_and_failures():
    cloud = [room("1", "혼자")]
    m = match_room("혼자", set(), cloud, 1)
    assert m.room.id == "1" and m.evidence == "unique-title"
    assert match_room("혼자", set(), cloud, 2).room is None  # PC에 같은 이름이 둘
    assert match_room("없음", set(), cloud, 1).room is None
    assert match_room("혼자", {"x"}, [room("1", "혼자", ["y"])], 1).room is None  # 파일명 불일치


def test_cloud_response_parsing():
    rooms = parse_rooms([{"data": {"list": [{"hashedChatId": "a", "title": "방", "chatType": "MultiChat", "count": 3}]}}])
    assert rooms == {"a": {"title": "방", "chatType": "MultiChat", "count": 3}}
