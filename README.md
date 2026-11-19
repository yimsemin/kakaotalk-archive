# kakaotalk-archive

Windows 카카오톡 PC의 대화방(1:1, 나와의 대화, 그룹)을 방별 폴더에 평문으로 백업하고, 백업을 검증하며, 승인한 톡클라우드 파일만 정리하는 비공식 도구입니다. 개발 중이며 현재 메시지 백업, 톡클라우드 첨부·미디어 다운로드, 백업 검증이 있습니다. 사용법은 아래 "대시보드로 쓰기"와 "명령줄로 쓰기"를 봅니다. 계획은 [docs/plan.md](docs/plan.md), 확인한 사실은 [docs/findings.md](docs/findings.md), 카카오톡 순회 실행 절차는 [docs/runbook.md](docs/runbook.md)입니다.


## 대시보드로 쓰기 (명령어를 모르는 분은 여기부터)

1. 처음 한 번: [uv](https://docs.astral.sh/uv/getting-started/installation/)를 설치합니다. 톡클라우드를 쓰려면 Chrome도 있어야 합니다.
2. 이 폴더의 `KakaoTalk-Archive.cmd`를 더블클릭합니다. 검은 창(터미널)이 열리고 잠시 뒤 브라우저에 대시보드가 열립니다(처음에는 필요한 것을 내려받느라 오래 걸릴 수 있습니다).
3. '현황'에서 백업된 방·텍스트·사진·동영상·첨부 파일의 양과 작업별 상태(탭과 같은 이름)를 보고, [백업 폴더 열기]로 백업 폴더를 엽니다. 아래 탭(대화 내보내기 / 첨부파일 백업 / 첨부파일 삭제 / 점검하기)에서 작업을 골라 [실행]을 누르면 진행 상황과 로그(시각이 붙고 `logs/` 폴더에도 저장됩니다)가 화면에 나옵니다. 카카오톡 목록 맨 위에 고정(핀)한 방이 있으면 '대화 내보내기' 탭에 그 수를 입력합니다(설정 파일에 저장됩니다).
4. 카카오톡을 조작하는 작업은 도는 동안 PC를 쓰지 말고, 휴대폰으로 대화를 읽거나 보내지 마세요. 멈추려면 키보드의 **F9** 키를 누르거나 화면의 [멈추기]를 누릅니다. 처리 중이던 방까지 마치고 멈추며 그때까지 내보낸 내용은 저장됩니다.
5. 끝낼 때는 화면의 [대시보드 종료]를 누르거나 검은 창을 닫습니다. 검은 창이 켜져 있는 동안만 대시보드가 동작합니다. 작업 중에 창을 닫으면 작업도 멈춥니다.

대시보드는 이 PC(`127.0.0.1`)에서만 열리고 외부에서 접속할 수 없습니다. 카카오톡 화면 조작은 Windows 전용입니다.

## 명령줄로 쓰기

```bash
uv sync
uv run python -m kakaotalk_archive snapshot --headed   # 전용 Chrome 창에서 톡클라우드에 로그인(로그인은 창을 닫으면 사라지므로 snapshot·download는 --headed로 실행)
uv run python -m kakaotalk_archive download --dry-run --headed  # 받을 항목 수·용량만 센다
uv run python -m kakaotalk_archive download --headed            # 첨부·사진·동영상을 방 폴더로 받는다(파일 수정 시각은 방에 올라온 시각)(--room <방 ID>로 한 방만)
uv run python -m kakaotalk_archive download --full --headed     # 전체 점검: 바뀌지 않은 방도 모든 항목을 다시 조회한다
uv run python -m kakaotalk_archive verify            # 백업 검증: 방별 일치/의심/판정 불가를 archive/verify.md에 쓴다(읽기 전용. --hash는 받은 파일 해시를 다시 계산)
uv run python -m kakaotalk_archive cleanup --room <방 ID> --limit 1 --headed   # 톡클라우드 정리 dry-run: 로컬에서 검증된 항목만 후보로 보여 주고 승인 토큰을 낸다(설정의 [cleanup] allow에 방 ID 필요)
uv run python -m kakaotalk_archive cleanup --room <방 ID> --limit 1 --approve <토큰> --headed   # 승인한 후보만 톡클라우드 휴지통으로 옮긴다(영구 삭제 없음, 로컬 파일은 그대로)
uv run python -m kakaotalk_archive download --headed --max-gb 5 --delay 1   # 1회 상한(5GB)과 요청 전 대기(1초). `--workers`로 동시 수(기본·최대 5)를 줄인다. 다시 실행하면 이어서 받는다
uv run python -m kakaotalk_archive run                 # 지난번 이후 바뀐 방만(첫 실행은 끝까지)
uv run python -m kakaotalk_archive run --full          # 전체 백업: 끝까지
uv run python -m kakaotalk_archive run --since 2026-01-01   # 마지막 메시지가 그 날짜 이후인 방까지만(방의 대화는 처음부터 전부 저장)
uv run python -m kakaotalk_archive run --only-unread   # 안읽은 방만 읽어 백업(읽음 처리됨)
uv run python -m kakaotalk_archive run --inbox-only    # 내보내기만 하고 백업은 갱신하지 않는다(파일은 archive/_inbox에 남음)
uv run python -m kakaotalk_archive process             # archive/_inbox에 있는 내보내기를 백업에 저장(다음 run도 함께 저장)
uv run pytest
```

`run`은 카카오톡 PC '전체' 탭을 순회해 방을 내보낸 뒤 저장하고 `archive/report.md`와 방 목록 `archive/index.md`를 씁니다(AI가 자료를 찾을 때 이 목록부터 읽고 해당 방 폴더만 엽니다). 방 폴더는 `archive/<방 ID>_<제목>/`(톡클라우드에 없는 방은 `pc-…` ID)이고 `messages/YYYY-MM.txt`, `files/`, `media/`, `manifest.json`, `attachments.json`이 들어 있습니다. 백업 범위는 PC에 저장된 대화입니다.

`run`과 `process`는 톡클라우드 스냅샷으로 `archive/cloud_snapshot.json`을 읽습니다(`snapshot`이 만들며 `--cloud`로 다른 파일을 지정). 스냅샷 형식은 [docs/plan.md](docs/plan.md)에 있습니다.

## 설정

설정은 선택입니다. [config.example.toml](config.example.toml)을 `config.local.toml`로 복사해 고칩니다(git에 올라가지 않음). 제외·허용할 방(`[backup]`), 이름이 같은 방의 대응(`[match]`), 맨 위에 고정한 방 수(`[walk]`), 톡클라우드 정리를 허용할 방(`[cleanup]`)을 정하며, `[match]`를 뺀 항목의 알 수 없는 키나 잘못된 값은 오류로 알립니다(그 밖의 항목은 무시).

## 읽음 처리 안내

이 도구는 카카오톡 PC에서 대화방을 열어 대화를 내보냅니다. 방을 열면 그 방의 안읽음 표시가 사라지고 상대에게 읽음으로 보일 수 있습니다. 사람이 아니라 프로그램이 대화를 읽어 안읽음 표시를 없앤다는 뜻입니다. 명령줄에서는 안읽음 방을 기본으로 건너뛰며 `--only-unread`·`--read-unread`로 명시했을 때만 엽니다. 대시보드의 '안읽은 방도 읽어서 백업'은 기본으로 선택되어 있으니 원하지 않으면 해제하세요. 안읽은 방을 열 때는 도는 동안 폰 등 다른 기기로 메시지를 읽지 말고 가만히 두어야 합니다.

## 이용약관과 개인정보 안내

- 카카오톡 클라이언트를 자동화하는 것은 카카오톡 이용약관을 위반할 수 있고, 계정이 제한될 수 있습니다. 책임은 사용자에게 있습니다.
- 백업에는 상대방의 개인정보가 들어 있습니다. 보관과 이용은 사용자가 관련 법령에 맞게 책임집니다.
- 이 도구는 카카오와 관련 없는 비공식 도구입니다.
