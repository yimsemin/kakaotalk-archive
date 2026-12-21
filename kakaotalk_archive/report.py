"""백업 처리 보고서(archive/report.md)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Report:
    saved: list[tuple[str, str, int, str]] = field(default_factory=list)  # (ID, 제목, 늘어난 메시지, 근거)
    local: list[tuple[str, str]] = field(default_factory=list)  # 클라우드에 없어 PC ID로 저장한 방 (제목, 사유)
    excluded: list[tuple[str, str]] = field(default_factory=list)
    by_search: list[tuple[str, list[str]]] = field(default_factory=list)  # 말한 기록은 없지만 검색에 나와 저장한 방 (제목, 이름)
    search_error: str = ""
    skipped: list[tuple[str, str]] = field(default_factory=list)  # 저장하지 못한 방 (제목, 사유)
    empty: list[str] = field(default_factory=list)  # 메시지 본문이 없어(비었거나 입퇴장 기록만) 저장하지 않은 PC 전용 방
    new_rooms: list[str] = field(default_factory=list)
    removed_rooms: list[str] = field(default_factory=list)
    renamed_rooms: list[tuple[str, str]] = field(default_factory=list)
    merged_local: int = 0  # 클라우드 방으로 합쳐 정리한 PC ID 폴더 수
    uncertain: list[tuple[str, str]] = field(default_factory=list)  # (제목, PC 방 ID) 이름이 같은 PC 방이 여럿이라 이름만으로 맞춘 매칭이 불확실한 방

    def summary(self) -> str:
        """화면 로그용 한 줄 요약. 0건인 항목은 빼고, 자세한 내용은 report.md로 안내한다."""
        parts = [f"저장 {len(self.saved)}개 방(새 메시지 {sum(s[2] for s in self.saved)}건)"]
        parts += [f"{label} {n}" for label, n in (("PC 전용 저장", len(self.local)), ("저장 못함", len(self.skipped)), ("내용 없어 건너뜀", len(self.empty)),
                                                  ("매칭 불확실", len(self.uncertain)), ("설정으로 제외", len(self.excluded)), ("검색으로 추가 저장", len(self.by_search))) if n]
        return f"백업 갱신: {' · '.join(parts)}. 자세한 내용은 archive/report.md"

    def markdown(self) -> str:
        out = [f"# 백업 보고서 ({datetime.now():%Y-%m-%d %H:%M})", ""]
        out.append(f"- 저장 {len(self.saved)}개 방, 새 메시지 {sum(s[2] for s in self.saved)}건")
        out.append(f"- 클라우드에 없어 PC ID로 저장 {len(self.local)}개 방")
        out.append(f"- 저장하지 못함 {len(self.skipped)}개 방, 내용 없어 저장 안 함 {len(self.empty)}개 방")
        out.append(f"- 매칭이 불확실한 방 {len(self.uncertain)}개, 합쳐 정리한 PC ID 폴더 {self.merged_local}개")
        out.append(f"- 설정으로 제외 {len(self.excluded)}개")
        out.append(f"- 클라우드 방 목록 변화: 새 {len(self.new_rooms)}, 사라짐 {len(self.removed_rooms)}, 이름 변경 {len(self.renamed_rooms)}")
        for heading, rows in (
            ("클라우드에 없어 PC ID로 저장한 방", [f"{t} — {r}" for t, r in self.local]),
            ("저장하지 못한 방", [f"{t} — {r}" for t, r in self.skipped]),
            ("내용이 없어 저장하지 않은 방(비었거나 입퇴장 기록만 있는 PC 전용 방)", self.empty),
            ('매칭이 불확실한 방(이름이 같은 PC 방이 여럿, 파일명 근거 없음). 맞는 클라우드 방을 아시면 config.local.toml의 [match]에 `<PC 방 ID> = "<클라우드 방 ID>"`(PC 전용이면 "none")를 적으세요',
             [f"{t} ({lid})" for t, lid in self.uncertain]),
            ("대화한 기록은 없지만 카카오톡 검색에 나와 저장한 방", [f"{t} — {', '.join(n)}" for t, n in self.by_search]),
            ("카카오톡 검색 확인을 마치지 못함(대상이 아닌 방의 내보내기는 _unverified 폴더에 남김)", [self.search_error] if self.search_error else []),
            ("새 클라우드 방", self.new_rooms),
            ("사라진 클라우드 방", self.removed_rooms),
            ("이름이 바뀐 방", [f"{a} → {b}" for a, b in self.renamed_rooms]),
        ):
            if rows:
                out += ["", f"## {heading}", *[f"- {row}" for row in rows]]
        return "\n".join(out) + "\n"
