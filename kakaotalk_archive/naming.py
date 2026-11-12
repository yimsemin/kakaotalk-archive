"""방 폴더 이름: <고정 ID>_<대화방 제목> (제목은 Windows에서 안전하게 정리)."""
import re

_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$", re.IGNORECASE)
MAX_TITLE = 60


def safe_title(title: str) -> str:
    text = re.sub(r"\s+", " ", _FORBIDDEN.sub("_", title)).strip(" .")
    text = text[:MAX_TITLE].strip(" .")
    if not text:
        return "제목없음"
    return f"_{text}" if _RESERVED.match(text) else text


def folder_name(room_id: str, title: str) -> str:
    return f"{room_id}_{safe_title(title)}"
