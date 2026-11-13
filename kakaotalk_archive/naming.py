"""저장 이름 규칙: 방 폴더 <고정 ID>_<대화방 제목>, 첨부 파일 <생성 시각>_<항목 ID>[_<원래 이름>].<확장자> (Windows에서 안전하게 정리)."""
import os
import re
from datetime import datetime

PC_PREFIX = "pc-"  # 톡클라우드에 없는 방의 ID 접두사(PC 내보내기로 만든 ID)
_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$", re.IGNORECASE)
_STORED_NAME = re.compile(r"^\d{8}-\d{6}_[0-9a-f]+_?")
MAX_TITLE = 60


def is_local_id(room_id: str) -> bool:
    return room_id.startswith(PC_PREFIX)


def safe_title(title: str) -> str:
    text = re.sub(r"\s+", " ", _FORBIDDEN.sub("_", title)).strip(" .")
    text = text[:MAX_TITLE].strip(" .")
    if not text:
        return "제목없음"
    return f"_{text}" if _RESERVED.match(text) else text


def folder_name(room_id: str, title: str) -> str:
    return f"{room_id}_{safe_title(title)}"


def split_original(original: str) -> tuple[str, str]:
    """원래 파일명을 저장용 (이름, 확장자)로 정리한다."""
    stem, ext = os.path.splitext(original)
    return re.sub(r"\s+", " ", _FORBIDDEN.sub("_", stem)).strip(" .")[:80], _FORBIDDEN.sub("_", ext)[:12]


def attachment_name(created_ms: int | str, item_id: str, original: str | None, extension: str | None) -> str:
    """첨부 파일 이름: <생성 시각>_<항목 ID>[_<원래 이름>].<확장자>. 항목 ID로 고유하고 같은 파일을 다시 받아도 이름이 같다."""
    stamp = datetime.fromtimestamp(int(created_ms) / 1000).strftime("%Y%m%d-%H%M%S") if created_ms else "00000000-000000"
    if original:
        stem, ext = split_original(original)
    else:
        stem, ext = "", (f".{extension}" if extension else "")
    return f"{stamp}_{item_id}" + (f"_{stem}" if stem else "") + ext


def original_part(stored_name: str) -> str:
    """저장된 첨부 파일 이름에서 <생성 시각>_<항목 ID>_ 를 뺀 원래 이름 부분(attachment_name의 역)."""
    return _STORED_NAME.sub("", stored_name)
