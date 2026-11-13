"""파일 읽기·쓰기. 쓰기는 임시 파일에 쓴 뒤 바꿔치기해, 도중에 멈춰도 기존 파일이 깨지지 않는다."""
from __future__ import annotations

import json
from pathlib import Path


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def read_json(path: Path, default=None):
    """파일이 없으면 default(없으면 빈 dict)를 돌려준다."""
    if not path.exists():
        return {} if default is None else default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data, indent: int = 2) -> None:
    write_text(path, json.dumps(data, ensure_ascii=False, indent=indent) + "\n")
