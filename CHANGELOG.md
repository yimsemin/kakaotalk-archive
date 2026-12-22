# Changelog

## [Unreleased]

### Added
- 로컬 대시보드(`KakaoTalk-Archive.cmd`)와 명령줄.
- 톡클라우드 방 목록 수집(`snapshot`).
- 카카오톡 PC 대화 내보내기(`run`): 1:1·나와의 대화·그룹을 방별 폴더에 평문으로 저장한다. 증분 병합, 전체·기간 지정, 안읽은 방 읽기 선택, F9로 멈추기.
- 백업 대상 고르기: 모든 방 또는 사람 조건과 직접 넣고 뺀 방. 말한 적 없는 참여자의 방은 카카오톡 채팅 검색으로 찾는다.
- 첨부·사진·동영상 받기(`download`): 이어받기, SHA-256 기록.
- 백업 검증(`verify`): 메시지 수와 받은 파일을 대조해 방별로 일치·의심·판정 불가를 보고한다.
- 톡클라우드 정리: 후보 제안(`suggest`)과, 검증한 파일을 승인받아 휴지통으로 옮기기(`cleanup`).
- 백업 폴더 지정·이동(`folder`).
- 대시보드 예약 실행(시험 중): 켜 둔 동안 정한 시각에 PC를 쓰지 않으면 대화 내보내기를 시작한다.
- 에이전트·스크립트용 상태 조회(`status --json`)와 한 번에 갱신(`refresh`). [규격](docs/agent-interface.md)
- 분리 데스크톱에서 백업(Windows 전용, 시험 중): `KakaoTalk-Archive-Desktop.cmd`, `desktop --run`. Windows 암호는 원하면 저장해 다시 입력하지 않는다.
