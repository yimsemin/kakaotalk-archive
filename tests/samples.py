"""테스트에서 같이 쓰는 내보내기 샘플과 스냅샷 만들기."""
import json
from pathlib import Path

SEP1 = "--------------- 2024년 1월 2일 화요일 ---------------"
SEP2 = "--------------- 2024년 2월 3일 토요일 ---------------"
HEAD = "철수 님과 카카오톡 대화\n저장한 날짜 : 2024-03-01 10:00:00\n\n"
BODY = f"""{SEP1}
[철수] [오전 9:05] 안녕
[나] [오전 9:06] 여러 줄
둘째 줄
[철수] [오후 1:00] 파일: a.pdf
영희님이 들어왔습니다.
{SEP2}
[나] [오후 2:00] 사진
"""
OTHER = """--------------- 2025년 5월 6일 화요일 ---------------
[영희] [오전 7:00] 다른 방의 첫 메시지
[나] [오전 7:01] 답장
"""
JOIN = "--------------- 2024년 1월 2일 화요일 ---------------\n영희님이 들어왔습니다.\n"


def write_snapshot(tmp_path: Path, *rooms, name: str = "snap.json") -> Path:
    """rooms: (ID, 제목[, 파일명 목록]) 튜플들."""
    snap = tmp_path / name
    snap.write_text(json.dumps({"rooms": [
        {"hashedChatId": r[0], "title": r[1], "chatType": "DirectChat", "files": list(r[2]) if len(r) > 2 else []} for r in rooms
    ]}, ensure_ascii=False), encoding="utf-8")
    return snap


def make_inbox(tmp_path: Path, **files: str) -> Path:
    """archive/_inbox를 만들고 files(이름=내용)를 넣는다. archive 경로를 돌려준다."""
    root = tmp_path / "archive"
    (root / "_inbox").mkdir(parents=True)
    for name, text in files.items():
        (root / "_inbox" / f"{name}.txt").write_text(text, encoding="utf-8")
    return root


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))
