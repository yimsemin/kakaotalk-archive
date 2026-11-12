# Changelog

## Unreleased

### Added
- 카카오톡 PC 대화 내보내기 순회(`run`)와 방별 폴더 저장: 증분 병합, 클라우드 ID 또는 PC ID(`pc-…`) 폴더, 이름이 같은 방의 대응 설정(`[match]`), 처리 보고서.
- 순회 정책: 지난번 확인 시각 기준 멈춤 규칙, `--full`, `--since`, 안읽음 읽기(`--only-unread`, `--read-unread`), 연속 실패 중단.
- 톡클라우드 방 목록 수집(`snapshot`)과 첨부·사진·동영상 다운로드(`download`): 동시 5개, 요청 속도 조절과 429 중단, 이어받기, SHA-256 기록, 바뀐 방만 확인하는 빠른 동기화(`--full`로 전체 점검).
- 조사 결과(`docs/findings.md`), 계획(`docs/plan.md`), 순회 실행 절차(`docs/runbook.md`), 화면 진단 스크립트(`scripts/`), 테스트.

### Removed
- 패키지로 대체된 Phase 0 시험 스크립트(목록 순회·검색·방 내보내기 시험).
