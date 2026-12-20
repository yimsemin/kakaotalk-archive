# 기계가 읽는 출력과 종료 코드 (status --json 등)

AI 에이전트나 스크립트가 이 프로그램의 출력(`status --json`)과 종료 코드를 읽을 때 보는 규격이다. 프로젝트 폴더에서 `uv run python -m kakaotalk_archive <명령>`으로 실행한다. 사용자 화면(대시보드)은 [README](../README.md)에 있다.

## 읽기: 상태와 백업 폴더

| 명령 | 하는 일 | 접속 |
|---|---|---|
| `status [--json]` | 백업 폴더, 마지막으로 대화를 확인한 시각, 사용자가 해야 할 일 | 안 함 |
| `folder` | 지금 백업 폴더 경로 | 안 함 |

백업 폴더의 `index.md`가 방 목록이다. 에이전트는 이 목록에서 방을 고른 뒤 그 방 폴더의 `messages/YYYY-MM.txt`만 연다. 백업 폴더의 위치는 설정의 `[archive] path`로 정하며 `status`가 절대 경로로 알려 준다.

## 쓰기: 백업을 최신으로 만드는 명령

모두 사용자가 있는 PC에서만 실행할 수 있다. 아래 순서를 한 명령으로 잇는 `refresh`는 [한 번에 갱신](#한-번에-갱신-refresh)에 있다.

| 순서 | 명령 | 사용자가 해야 하는 것 |
|---|---|---|
| 1 | `snapshot --headed` | 열린 Chrome 창에서 톡클라우드에 로그인 |
| 2 | `run --yes` | 실행하는 동안 마우스·키보드를 쓰지 않기. 카카오톡 PC는 로그인된 상태, 대화방 창은 모두 닫힌 상태. 연 방은 읽음 처리됨(`--read-unread`·`--only-unread`를 주지 않으면 안읽은 방은 열지 않음) |
| 2 (대안) | `desktop --run -- <run 옵션>` | 분리 데스크톱을 쓸 수 있는 PC에서 2번 대신 쓴다. 사용자는 PC를 계속 쓸 수 있다. 아래 '분리 데스크톱에서 백업' 참고 |
| 3 | `download --headed` | 열린 Chrome 창에서 로그인 |
| 4 | `verify` | 없음 |

`run`은 지난번에 확인한 시각 이후에 바뀐 방만 처리하고 멈춘다([README](../README.md#명령줄로-쓰기)). `--yes`는 시작 전 안내와 확인 질문만 생략하며 순회 범위·안읽은 방 처리는 바꾸지 않는다. 톡클라우드 로그인은 최대 5분 기다리고, 로그인되지 않으면 종료 코드 2로 끝난다. 쓰기 명령이 끝나면 `status --json`을 다시 읽어 `needs_user`가 비었는지 확인한다.

### 분리 데스크톱에서 백업(`desktop --run`)

`desktop --run -- <run 옵션>`은 분리 데스크톱(Windows 자식 세션)을 열고 그 안에서 카카오톡을 켜 `run --yes <run 옵션>`을 실행한다. `run`이 끝나면 분리 데스크톱을 끝내고, **`run`의 종료 코드**로 끝난다(아래 표). 사용자가 분리 데스크톱을 열기 전에 취소하거나 열지 못하면 2다. 사용자의 마우스·키보드를 점유하지 않지만, 시작할 때 사용자가 두 가지를 직접 해야 한다.

1. 명령이 연 검은 창에서 **Enter**를 누른다(`N`은 취소). 기존 화면의 카카오톡이 로그아웃될 수 있다는 안내가 보인다.
2. 곧 뜨는 분리 데스크톱 창에서 **Windows 암호**를 입력한다. 에이전트는 대신 입력하지 못한다.

명령은 이 두 단계가 끝나고 `run`이 끝날 때까지 돌아오지 않으므로 에이전트는 백그라운드로 실행하고 `status --json`을 읽어 진행을 본다.

- `desktop_job.state`: `waiting_user`(검은 창 Enter 대기) → `opening`(암호 대기) → `running` → `finished`/`failed`. 사용자 대기 중이면 `needs_user`에 `desktop_waiting_user`·`desktop_waiting_password`가 나온다(15분 안에 갱신된 기록만).
- 끝난 뒤 `last_run`(종료 코드·결과)을 읽는다. 분리 데스크톱 안의 `run`이 5분 안에 시작하지 않으면 실패(2)로 끝낸다.
- 못 쓰는 PC: Windows 자식 세션이 꺼져 있거나, 다른 프로그램이 분리 데스크톱을 쓰는 중이면(그 분리 데스크톱에는 연결하지도 끝내지도 않는다) 2로 끝난다. 이때는 위 2번의 `run --yes`를 쓰고, 사용자에게 실행하는 동안 마우스·키보드를 쓰지 말라고 안내한다.
- 분리 데스크톱 창을 중간에 닫으면 확인 창에서 백업(run)이 중단된다고 알린다. 연결만 끊겨도 안의 `run`은 계속되며, 끝난 뒤 `status --json`으로 확인한다.
- run 옵션은 영숫자·`.`·`-`·`_`·`:`·`=`·`/`만 쓸 수 있다(`--yes`는 자동으로 붙는다).

## 한 번에 갱신: `refresh`

`refresh --mode text|files|full [--read-unread] [--method auto|desktop|direct] [--yes] [--json]`은 쓰기 순서를 한 명령으로 이어 실행한다(Windows 전용). `--mode`는 **무엇을 백업할까**를 고른다.

| 모드 | 백업하는 것 | 단계(직렬) |
|---|---|---|
| `text` | 대화만 | (24시간 안의 스냅샷이 없으면 목록 수집) → 대화 내보내기·저장 → 검증 |
| `files` | 파일(첨부)만 | 목록 수집 → 첨부 받기 → 검증 |
| `full` | 대화와 파일 | 목록 수집 → 대화 내보내기·저장 → 첨부 받기 → 검증 |

세 모드 모두 **지난번에 백업한 곳 이후의 새 것만** 가져온다(전부 다시 하지 않는다). 확인한 동작:

- 대화 내보내기: 지난번에 끝까지 확인한 시각 이후에 바뀐 방만 처리한다(`run`의 기본, `--full`·`--since`는 쓰지 않는다).
- 첨부 받기: 바뀌지 않은 방은 건너뛰고, 바뀐 방은 새 항목만 확인해 받는다(`download`의 기본, `--full`은 쓰지 않는다).
- 전부 다시 하는 단계(증분이 아님): **목록 수집**은 매번 톡클라우드의 방 목록과 파일명을 새로 모은다(방 매칭에 쓴다. `text`는 24시간 안의 것을 다시 쓴다). **검증**은 백업 전체를 매번 읽는다(해시 비교는 하지 않음).

- **병렬**: `desktop` 방식에서 목록 수집(Chrome 로그인)이 필요한 모드(`text`는 스냅샷이 오래됐을 때, `full`)는 톡클라우드 목록 수집과 분리 데스크톱의 대화 내보내기를 **동시에** 시작한다. 사용자는 Chrome 로그인과 검은 창의 Enter·Windows 암호를 한꺼번에 안내받는다(`needs_user`에 둘이 같이 나온다). 대화 내보내기는 `run --inbox-only`로 백업에 쓰지 않고 `_inbox`에만 두며, 두 단계가 모두 끝난 뒤 새 목록으로 방을 확인해 저장한다(`save` 단계, `process`). 목록 수집 결과가 방 매칭의 입력이라 저장만 뒤로 미룬 것이다. 두 작업은 서로 다른 파일(`cloud_snapshot.json`과 `_inbox`)을 쓴다. 내보내기가 중단(2)되면 저장하지 않고 `_inbox`와 `pending`을 남긴다.
- **직렬인 이유**: `direct`(이 화면) 방식은 내보내는 동안 마우스·키보드를 쓰므로 Chrome 로그인을 동시에 요구할 수 없다. 첨부 받기는 방 폴더가 정해진 뒤에야 할 수 있어 저장 뒤에 한다.
- 그 밖의 단계는 한 번에 하나씩 실행해 같은 백업 파일을 동시에 쓰지 않는다. 사용자 행동은 앞쪽 몇 분 안에 몰린다. 그 뒤에는 자리를 비워도 끝까지 간다.
- `--method auto`(기본)는 분리 데스크톱을 쓸 수 있으면 `desktop`, 아니면 `direct`(이 화면에서 `run --yes`, 마우스·키보드 점유)다. `status --json`의 `refresh_method`는 `auto`를 이 PC에서 풀어 본 **실제로 쓸 방식**이며, 어느 PC에서든 `--method desktop|direct`로 고정해 부를 수 있다. `files`는 대화를 내보내지 않으므로 방식과 상관없다.
- `--read-unread`(기본 꺼짐): 켜면 `run`의 `--read-unread`를 그대로 넘겨 안읽은 방도 열어서 백업한다(읽음 처리됨). 끄면 안읽은 방은 열지 않는다. `files`에서는 쓰지 않는다.
- 톡클라우드 로그인: `desktop` 방식은 Chrome을 받기까지 열어 두어 1번이다. `direct` 방식은 내보내기가 화면을 쓰므로 Chrome을 닫았다가 받기 때 다시 연다. 프로필에 로그인이 남아 있으면 다시 묻지 않지만, 아니면 받기 단계에서 로그인을 기다리다(5분) 중단한다.
- `--yes`는 시작 전 확인 질문만 끈다. `--yes`를 쓰면 `precautions`에서 `consent`가 `true`인 항목(`--read-unread`를 켰다면 그 항목 포함)은 사용자의 동의를 미리 받아야 한다. 내보내기 범위는 `run`의 기본값 그대로이고, `--read-unread`를 켜지 않으면 안읽은 방은 열지 않는다.
- `--json`: 진행 문구는 표준 오류로, 끝나면 `status --json`과 같은 한 줄을 표준 출력으로 낸다.
- 종료 코드는 단계 중 가장 나쁜 것이다: 한 단계라도 2(중단)면 그 단계에서 멈추고 2, 아니면 3 > 1 > 0. 검증의 의심(1)은 상시 상태라 세지 않는다. 어느 단계에서 왜 멈췄는지는 `job.message`에 있다.
- 사용자가 분리 데스크톱을 열기 전에 취소하면 `job.state`가 `stopped`다. Ctrl+C는 처리 중이던 방까지 마치고 멈춘다.

## 서버를 띄우는 명령

`status`, `refresh`, `cleanup`, `snapshot`, `download`, `run`, `verify`, `suggest`, `folder`는 서버를 띄우지 않는다(실행하고 끝난다). 서버(로컬 웹 서버)를 띄우는 것은 사람이 쓰는 두 가지뿐이다.

| 명령 | 서버 |
|---|---|
| `dashboard` (`KakaoTalk-Archive.cmd`) | `127.0.0.1`의 8765번부터 비어 있는 포트(20개까지)에 대시보드를 띄운다. 이 PC에서만 접속된다 |
| `desktop` | 서버가 아니라 분리 데스크톱 창이다. 안에서 `dashboard`가 뜬다 |

에이전트는 두 명령을 쓸 필요가 없다. 켜져 있는지는 `status`가 아니라 아래로 알아본다.

- **중복 실행 방지**: 대시보드는 시작할 때 `logs/dashboard.lock`을 잠그고 `logs/dashboard.url`에 주소를 적는다. 이미 켜져 있으면(잠금이 잡혀 있으면) 새로 띄우지 않고 그 주소를 브라우저로 열며 종료 코드 4로 끝난다. 잠금은 운영체제가 쥐고 있어 프로세스가 비정상으로 끝나도 풀리므로, 남은 주소 파일 때문에 막히지 않는다. 다른 Windows 세션(기존 화면↔분리 데스크톱)의 대시보드는 열지 않고 안내만 한다.
- **켜져 있는 서버 알아보기**: `GET /api/ping`은 토큰 없이 `{"ok": true, "tool": "kakaotalk-archive", "session": <Windows 세션 번호>}`를 돌려준다(상태는 담지 않음). 주소는 `logs/dashboard.url`의 첫 줄이다.
- **언제 끝나는가**: ① 화면의 [종료] 버튼(작업이 돌고 있으면 거절) ② 검은 창에서 Ctrl+C ③ 검은 창 닫기(로그오프·시스템 종료 포함). **브라우저 탭을 닫아도 서버는 계속 켜져 있다**: 작업이 도는 중에 탭만 닫아도 백업이 끊기지 않게 하려는 것이다. 작업이 끝나도 서버는 켜져 있다.
- **남는 프로세스**: ①②는 돌던 작업과 그 아래 프로세스(Chrome 등)를 함께 끝낸다. ③은 이번에 고쳤다: 이전에는 검은 창을 닫으면 돌던 작업이 남을 수 있었고, 이제 창 닫기·로그오프·종료 이벤트에서 작업의 프로세스 트리를 끝낸다. 분리 데스크톱은 `desktop` 창이 닫히면 로그오프해 안의 프로그램을 모두 끝낸다([E4](roadmap.md#e4-분리-데스크톱-백업), `desktop --run`은 `run`이 끝나면 끝낸다).
- **`refresh`**: 서버를 띄우지 않는다. `refresh`가 비정상으로 죽으면 그 아래의 `run`·검은 창은 남을 수 있다(Ctrl+C는 처리 중이던 방까지 마치고 멈추게 한다).

## 호환 정책

`status --json`을 부르는 쪽이 늘어도 깨지지 않도록 다음을 지킨다.

- 같은 `schema` 번호 안에서는 **항목을 더하기만** 한다. 이 출력을 읽는 프로그램은 모르는 항목을 무시해야 한다. 이 약속은 `tests/test_status_golden.py`가 지킨다(필수 항목·형식을 고정하며, 항목을 더하면 이 시험의 목록도 고쳐야 하므로 실수로 규격이 바뀌면 먼저 실패한다).
- 항목의 이름을 바꾸거나 빼거나 뜻을 바꾸면 `schema`를 올린다.
- `schema`를 올리면 이전 번호는 `status --json --schema N`으로 **새 번호를 낸 릴리스부터 최소 2개 이후 릴리스까지(그리고 90일 이상)** 계속 낸다. 제거는 [CHANGELOG](../CHANGELOG.md)에 먼저 예고한다. 지원하지 않는 번호를 요청하면 다른 규격으로 속이지 않고 종료 코드 2로 끝난다. 지금은 번호 1만 있다.
- 기능이 있는지는 필드 유무가 아니라 `capabilities`로 판단한다. `capabilities`의 이름은 빼지 않는다.
- 종료 코드(0·1·2·3)와 `needs_user`·`notes`의 `code` 값도 같은 약속을 따른다: 더하기만 하고, 바꾸거나 빼면 `schema`를 올린다.

## 종료 코드

| 코드 | 뜻 |
|---|---|
| 0 | 성공 |
| 1 | 일부 실패(검증의 의심 항목, 받기 실패, 요청 제한) |
| 2 | 중단(로그인·화면·설정 문제, 연속 실패) |
| 3 | 순회했지만 거의 내보내지 못함 |

## 톡클라우드 정리: 삭제 후보 목록 전달

정리는 계정의 파일을 바꾸므로 사용자의 승인이 필요하다. 삭제 후보를 직접 정했으면 목록 CSV로 넘긴다.

1. CSV를 만든다. 열은 `방 ID`, `백업 파일명`이 필수이고 나머지 열은 무시한다(`suggest --out`이 만드는 형식).
2. 목록의 방 ID는 모두 설정의 `[cleanup] allow`에 있어야 한다. 이 설정은 사용자가 정한다.
3. `cleanup --list <목록.csv>`는 `[cleanup] allow`에 없는 방이 있으면 그 방 전체를 파일 수·방 이름과 함께 보여 주고 멈춘다. 허용은 사용자가 `config.local.toml`에 넣는다.
4. `cleanup --list <목록.csv>`는 접속 없이 후보와 승인 토큰만 보여 준다. 사용자가 승인하면 `cleanup --list <목록.csv> --approve <토큰> --headed`로 휴지통에 옮긴다. 이 PC에 받은 크기·해시가 맞는 항목만 후보가 된다.
5. 휴지통의 파일은 30일 뒤 영구 삭제되며 용량은 그때 줄어든다.

## `status --json`

한 줄 JSON을 표준 출력으로 낸다. 메시지 본문·방 이름은 담지 않는다.

| 항목 | 뜻 |
|---|---|
| `schema` | 규격 번호(지금 1). 항목을 빼거나 뜻을 바꾸면 올린다 |
| `tool`, `version` | 프로그램 이름과 버전 |
| `configured` | 백업 폴더가 있다 |
| `entry` | 에이전트가 먼저 읽을 파일(`index.md`). 없으면 `null` |
| `archive_dir`, `archive_exists` | 백업 폴더의 절대 경로와 존재 여부 |
| `last_success_at` | 마지막으로 목록 끝까지 순회를 마친 `run`의 시작 시각(ISO 8601, UTC). 이 시각 이전에 바뀐 방은 확인했다. 방 일부를 내보내지 못한 `run`도 이 시각을 옮기므로 `last_run.ok`와 함께 본다. 없으면 `null` |
| `last_run` | 지난 내보내기의 `at`, `ok`, `error`(`stopped`·`rooms_failed`·`unfinished`·`exit_code`), `failed_rooms`, `exit_code`·`outcome`(`ok`·`stopped`·`limit`·`aborted`, 모르면 `null`). 없으면 `null`. 끝났다는 기록이 없거나 종료 코드가 0이 아니면 `ok`는 `false` |
| `needs_user` | 사용자가 해야 할 일. 각 항목은 `code`, `message`, `kind`(`login`·`enter`·`password`·`approve`·`other`), `since`. **`since`가 있는 항목은 지금 이 순간 사용자의 행동을 기다리는 중**이며 끝나면 사라진다(로그인·Enter·Windows 암호). `since`가 `null`인 `kind: other` 항목은 기다림이 아니라 상태에 대한 할 일이다 |
| `notes` | 알아 두면 좋은 것(조치 필요 없음). 형식은 `needs_user`와 같다 |
| `steps` | 단계별 마지막 시각: `snapshot_at`, `download_at`, `verify_at`, `covered_through`. 앞의 셋은 기록 파일을 마지막으로 쓴 시각이라 상한·요청 제한으로 일찍 멈춘 실행도 갱신한다 |
| `verify` | 마지막 검증의 `rooms`, `ok`, `suspect`, `undecidable` |
| `desktop_job` | `desktop --run`의 진행 `state`·`updated_at`·`exit_code`·`message`. 쓴 적이 없으면 `null` |
| `job` | 지금 또는 마지막 작업. 없으면 `null`. `id`, `kind`(`refresh`·`run`·`download`·`desktop_run` 등), `state`(`running`·`waiting_user`·`finished`·`failed`·`stopped`), `stage`, `stage_label`(사용자에게 그대로 보여 줄 문구), `active_stages`(지금 실행 중인 단계 이름 목록. 병렬이면 둘 이상, 끝나면 `run` 같은 단계가 즉시 빠진다. 단계 이름: `snapshot`·`run`·`save`·`download`·`verify`), `done`·`total`·`unit`(알 수 없으면 `null`), `started_at`, `updated_at`, `message`, `exit_code`. `refresh`의 기록을 우선하고, 없으면 가장 최근에 갱신된 `desktop --run`·`run`·`download` 기록에서 만든다. 기록이 3분 넘게 멈춘 `refresh`는 `failed` |
| `log_file` | 작업 로그(UTF-8, 한 줄씩 추가, 마지막 `refresh` 기록)의 절대 경로. 없으면 `null`. 단계 진행과 결과만 담고 암호·인증 정보·메시지 본문은 담지 않는다(방 이름은 나올 수 있다) |
| `precautions` | 사용자에게 알릴 것 `[{step, message, consent}]`. `consent`가 `true`인 것은 시작 전에 사용자의 동의를 받아야 한다. `step`: `before`(시작 전)·`start`(시작 직후)·`run`(`active_stages`에 `run`이 있는 동안만 유효) |
| `refresh_method` | `refresh --method auto`가 이 PC에서 실제로 고를 방식(`desktop`·`direct`). `precautions`는 이 방식 기준 |
| `option_precautions` | 옵션을 켜면 더해지는 주의. 지금은 `read_unread`(`--read-unread`를 켰을 때의 `precautions` 항목). `precautions`는 `--mode full`에 옵션을 켜지 않은 기준이며, `files`에서는 로그인 안내뿐이다 |
| `capabilities` | 이 프로그램이 지원하는 기능 이름 목록. 이 출력을 읽는 프로그램은 필드가 있는지로 추측하지 말고 이 목록으로 기능을 판단한다. 이름은 더하기만 하고 바꾸거나 빼지 않는다. 현재: `status`, `refresh`, `desktop_run`, `job`, `log_file`, `precautions`, `needs_user_kind`, `verify`, `suggest_list`, `cleanup_list`, `cleanup_approve`, `dashboard_ping`, `refresh_files`, `refresh_read_unread` |
| `pending_exports` | 내보냈지만 백업에 저장하지 않은 대화 수 |
| `cleanup_allowed_rooms` | 정리를 허용한 방 수 |

`needs_user`의 `code`: `cloud_login`(`refresh`가 톡클라우드 로그인을 기다림), `desktop_waiting_user`(검은 창의 Enter)·`desktop_waiting_password`(Windows 암호)는 분리 데스크톱이 기록하며 입력이 끝나면 사라진다. `archive_missing`, `no_export_yet`, `last_run_incomplete`, `run_unfinished`, `pending_exports`, `desktop_waiting_user`, `desktop_waiting_password`. `notes`의 `code`: `verify_suspect`, `walk_cut`.

`schema`는 1로 두고 `last_run`의 `exit_code`·`outcome`과 코드 `run_unfinished`·`walk_cut`을 더했다(항목을 빼거나 뜻을 바꾼 것은 없다).

예(`refresh --mode full`이 로그인을 기다리는 중):

```json
{"schema": 1, "job": {"id": "refresh-20261220-101500", "kind": "refresh", "state": "waiting_user", "stage": "snapshot", "stage_label": "톡클라우드 목록 수집", "done": null, "total": null, "unit": null, "started_at": "2026-12-20T01:15:00.000Z", "updated_at": "2026-12-20T01:15:02.000Z", "message": "", "exit_code": null},
 "needs_user": [{"code": "cloud_login", "message": "Chrome 창에서 톡클라우드에 로그인하세요(로그인되어 있으면 그대로 두면 됩니다). 최대 5분 기다립니다.", "kind": "login", "since": "2026-12-20T10:15:02+09:00"}],
 "log_file": "D:\\KakaoBackup\\job.log",
 "precautions": [{"step": "run", "message": "연 대화방은 읽음 처리되어 상대에게 읽음으로 보일 수 있습니다. 안읽은 방은 열지 않습니다.", "consent": true}],
 "refresh_method": "desktop"}
```

(나머지 항목은 생략했다.) 항목 `job`·`log_file`·`precautions`·`refresh_method`와 `needs_user`의 `kind`·`since`는 `schema` 1에 더한 것이며 기존 항목은 바뀌지 않았다.
