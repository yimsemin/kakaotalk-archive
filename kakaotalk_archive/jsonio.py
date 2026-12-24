"""파일 읽기·쓰기. 쓰기는 임시 파일에 쓴 뒤 바꿔치기해, 도중에 멈춰도 기존 파일이 깨지지 않는다."""
from __future__ import annotations

import json
import time
from pathlib import Path


REPLACE_WAIT = 2.0  # 다른 프로세스(대시보드의 집계 등)가 파일을 읽는 동안 Windows는 바꿔치기를 거절한다. 읽기가 끝나기를 기다리는 시간(초)


def _replace(tmp: Path, path: Path) -> None:
    deadline = time.monotonic() + REPLACE_WAIT
    while True:
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    _replace(tmp, path)


def read_json(path: Path, default=None):
    """파일이 없으면 default(없으면 빈 dict)를 돌려준다."""
    if not path.exists():
        return {} if default is None else default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data, indent: int = 2) -> None:
    write_text(path, json.dumps(data, ensure_ascii=False, indent=indent) + "\n")
