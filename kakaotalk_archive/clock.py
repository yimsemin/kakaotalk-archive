"""기록에 남기는 시각 형식."""
from __future__ import annotations

from datetime import datetime


def now_iso() -> str:
    """지금 시각을 초 단위의 시간대 포함 ISO 문자열로(예: 2026-11-19T10:30:00+09:00)."""
    return datetime.now().astimezone().isoformat(timespec="seconds")
