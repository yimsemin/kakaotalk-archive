"""방 폴더의 manifest.json을 모아 AI가 먼저 읽는 방 목록(archive/index.md)을 만든다."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path


def _cell(text: str) -> str:
    return text.replace("|", "/").replace("\n", " ")


def build_index(root: Path) -> int:
    """index.md를 새로 쓰고 방 수를 돌려준다. 마지막 메시지 날짜가 늦은 방이 위에 온다."""
    rows = []
    for manifest in root.glob("*/manifest.json"):
        m = json.loads(manifest.read_text(encoding="utf-8"))
        attachments = 0
        att = manifest.parent / "attachments.json"
        if att.exists():
            data = json.loads(att.read_text(encoding="utf-8"))
            attachments = sum(len(v) for v in data.values())
        rows.append((m.get("lastDate") or "", m, manifest.parent.name, attachments))
    rows.sort(key=lambda r: r[0], reverse=True)
    lines = [
        "# 방 목록",
        "",
        f"생성: {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M')} (순회·저장 때마다 새로 만든다). 마지막 메시지 날짜가 늦은 방이 위에 있다.",
        "",
        "자료를 찾을 때는 이 표에서 방을 고른 뒤 해당 폴더의 `messages/YYYY-MM.txt`만 연다. 첨부는 폴더의 `files/`·`media/`에 있다.",
        "",
        "| 마지막 | 처음 | 메시지 | 첨부 | 종류 | 폴더(ID_방 이름) |",
        "|---|---|---|---|---|---|",
    ]
    for _, m, folder, attachments in rows:
        lines.append(
            f"| {m.get('lastDate') or ''} | {m.get('firstDate') or ''} | "
            f"{m.get('messageCount', 0)} | {attachments} | {m.get('chatType') or '-'} | {_cell(folder)} |"
        )
    (root / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(rows)
