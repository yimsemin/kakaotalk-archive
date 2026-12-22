"""대시보드에 나오는 기능 목록. 화면은 이 목록으로 만들어지고, 서버는 이 목록에 있는 명령·옵션만 실행한다.

기능을 더하려면 FEATURES에 항목 하나를 추가한다. status가 "planned"인 항목은 화면에 "준비 중"으로 보이며 실행할 수 없다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .control import STOP_KEY

READY, PLANNED = "ready", "planned"
SUGGEST_PATH = "/api/suggest"
CLEANUP_PREVIEW_PATH = "/api/cleanup/preview"
CLEANUP_APPROVE_PATH = "/api/cleanup/approve"
SCHEDULE_PATH = "/api/schedule"
# 화면의 탭. (id, 탭 이름, 안의 기능이 차례대로 하는 단계인가)
GROUPS = (
    ("backup", "백업", True),
    ("cleanup", "용량 정리", False),
)

TAG_SCREEN = "카카오톡 화면 조작"

WARN_TAGS = {TAG_SCREEN}  # 화면에서 강조해 보여 줄 태그
NOTICE_SCREEN = (
    "카카오톡 PC에 로그인하고 '채팅 > 전체' 화면을 열어 두세요.",
    "열려 있는 대화방 창은 모두 닫아 두세요. 열려 있는 방은 작업 중 자동으로 닫히며 입력 중이던 내용이 사라질 수 있습니다.",
    "내보내는 동안 이 화면의 마우스·키보드를 건드리지 말고 절전을 꺼 두세요.",
    "진행되는 동안 휴대폰이나 다른 기기에서 대화를 읽거나 보내지 마세요. 목록 순서와 안읽음 상태가 바뀌어 방을 놓칠 수 있습니다.",
    f"멈추려면 {STOP_KEY} 키(또는 [멈추기])를 누르세요. 처리 중이던 방까지 저장하고 멈춥니다.",
)
NOTICE_SCHEDULE = (
    "이 대시보드(검은 창)가 켜져 있는 동안만 동작합니다.",
    "그 시각에 카카오톡 PC가 로그인된 채 ‘채팅 > 전체’ 화면이고, 대화방 창이 모두 닫혀 있어야 합니다.",
    "Windows가 잠기거나 절전으로 들어가면 실행하지 못합니다. 그 시간에는 화면 잠금과 절전을 꺼 두세요.",
    "예약한 시각부터 2시간 안에 키보드·마우스를 10분 동안 쓰지 않으면 시작하고, 그렇지 않으면 그날은 건너뜁니다.",
    f"시작한 뒤에는 화면을 조작합니다. 멈추려면 {STOP_KEY} 키(또는 [멈추기])를 누르세요.",
)
NOTICE_DESKTOP = "내보내는 동안 PC를 계속 쓰려면 분리 데스크톱(시험 중)을 쓰세요: KakaoTalk-Archive-Desktop.cmd"


@dataclass(frozen=True)
class Choice:
    value: str
    label: str
    flags: tuple[str, ...] = ()  # 이 값을 고르면 명령에 붙는 옵션


@dataclass(frozen=True)
class Option:
    key: str
    label: str
    kind: str  # flag(체크) / int / float / choice / date / room
    flag: str = ""  # flag·int·float·date가 명령에 붙는 옵션 이름
    help: str = ""
    default: object = None
    choices: tuple[Choice, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    primary: bool = False  # 접힌 '더 많은 설정' 밖에 바로 보일 것인가
    setting: str = ""  # 비어 있지 않으면 명령 옵션이 아니라 설정 파일(config.local.toml)의 값(지금은 "pinned_rows")
    warn: str = ""  # 비어 있지 않으면 옵션 옆에 이 주의 문구를 강조해 보인다
    show_when: tuple[str, str] | None = None  # (다른 옵션의 key, 값): 그 옵션이 그 값일 때만 보이고 쓸 수 있다
    required: bool = False  # 보일 때 비워 둘 수 없다
    presets: tuple[tuple[str, int], ...] = ()  # date 옵션의 빠른 선택(이름, 오늘부터 며칠 전)
    last_range: bool = False  # date 옵션의 빠른 선택에 '지난 실행 구간'을 더한다(구간은 현황의 lastRun에서 온다)


@dataclass(frozen=True)
class Feature:
    id: str
    group: str
    title: str
    summary: str
    command: str = ""  # 하위 프로세스로 실행할 CLI 명령 이름
    status: str = READY
    tags: tuple[str, ...] = ()
    notice: tuple[str, ...] = ()  # 실행 전에 읽고 확인해야 하는 안내. 있으면 확인 체크가 있어야 실행된다
    fixed_flags: tuple[str, ...] = ()
    options: tuple[Option, ...] = field(default_factory=tuple)
    verify_after: bool = False  # 정상으로 끝나면 이어서 기본 검증(verify, 해시 제외)을 자동 실행하는가
    graceful_stop: bool = False  # 멈추기가 "처리 중이던 방까지 마치고 저장"인가(아니면 바로 끝냄)
    needs_screen: bool = False  # 카카오톡 화면을 쓰는가(Windows 전용)
    preview: str = ""  # 작업을 시작하지 않고 화면에서 바로 결과를 받을 주소
    review: str = ""  # 방 하나를 골랐을 때 옮길 파일을 검증해 보여 줄 주소
    approve: str = ""  # 후보를 검토한 뒤 승인할 주소
    schedule: str = ""  # 예약 실행을 저장할 주소(바로 실행하지 않는다)


LOGIN_HINT = "Chrome 창이 열리면 톡클라우드에 로그인하세요."


FEATURES: tuple[Feature, ...] = (
    Feature("snapshot", "backup", "톡클라우드 목록 수집", f"대화를 방별로 정확히 나누기 위한 목록입니다. 대화를 내보내기 전에 실행하세요. {LOGIN_HINT}",
            "snapshot", fixed_flags=("--headed",)),
    Feature("backup", "backup", "카카오톡 대화 내보내기", "카카오톡 PC 목록의 방을 위에서부터 차례로 열어 방별 폴더에 저장합니다.",
            "run", tags=(TAG_SCREEN,), notice=NOTICE_SCREEN, fixed_flags=("--yes",), verify_after=True, graceful_stop=True, needs_screen=True,
            options=(
                Option("scope", "무엇을 내보낼까요", "choice", default="latest", primary=True, choices=(
                    Choice("latest", "지난번 이후 바뀐 방만 (처음이면 끝까지)"),
                    Choice("since", "기간 지정: 이 날짜 이후에 대화가 있는 방만"),
                    Choice("full", "전체 다시 (목록 끝까지)", ("--full",)))),
                Option("since", "날짜", "date", "--since", "그 방의 대화는 처음부터 전부 저장합니다. 마지막 메시지가 이 날짜보다 오래된 방이 연달아 나오면 멈춥니다.",
                       primary=True, show_when=("scope", "since"), required=True, last_range=True, presets=(("1주일", 7), ("1개월", 30), ("3개월", 90), ("1년", 365))),
                Option("read_unread", "안읽은 방도 읽어서 백업", "flag", "--read-unread", primary=True, warn="주의", default=True,
                       help="안읽은 방을 열면 읽음 처리되어 상대에게 읽음으로 보일 수 있습니다. 해제하면 안읽은 방은 건너뜁니다."),
                Option("pinned_rows", "맨 위에 고정한 방 수", "int", help="목록 맨 위에 고정(핀)한 방의 수. 값은 설정 파일에 저장됩니다.", default=0, minimum=0, maximum=100, primary=True, setting="pinned_rows"),
                Option("save_mode", "내보낸 대화 저장 방식", "choice", default="merge", help="백업을 갱신하지 않으면 내보낸 파일은 백업 폴더의 _inbox에 남고, 다음 내보내기 때 함께 저장됩니다.", choices=(
                    Choice("merge", "기존 백업을 갱신하기 (기본값)"),
                    Choice("inbox", "내보낸 파일만 남기고 백업은 갱신하지 않기", ("--inbox-only",)))),
                Option("limit", "처리할 최대 방 수", "int", "--limit", "비워 두면 제한 없이 처리합니다. 처음 써 볼 때는 3~5처럼 작게 시작해 동작을 확인하세요.", minimum=1, maximum=100000),
                Option("max_minutes", "최대 실행 시간(분)", "float", "--max-minutes", "비워 두면 제한 없음", minimum=1, maximum=1440),
                Option("debug", "디버그 모드", "flag", "--debug",
                       "중단되거나 선택 표시가 없을 때의 화면을 logs/에 저장합니다. 채팅 목록이 보이므로 공유할 때 주의하세요."))),
    Feature("download", "backup", "첨부 받기", f"파일·사진·동영상을 방 폴더로 받습니다. 다시 실행하면 이어서 받습니다. {LOGIN_HINT}",
            "download", fixed_flags=("--progress", "--headed"), verify_after=True, options=(
                Option("dry_run", "받지 않고 개수·용량만 세기", "flag", "--dry-run", "처음에는 켜서 받을 양을 확인하세요.", primary=True),
                Option("full", "전체 확인", "flag", "--full", "바뀌지 않은 방도 모두 조회합니다. 오래 걸립니다."),
                Option("max_items", "이번에 받을 최대 항목 수", "int", "--max-items", "비워 두면 제한 없음", minimum=1, maximum=10_000_000),
                Option("max_gb", "이번에 받을 최대 용량(GB)", "float", "--max-gb", "비워 두면 제한 없음", minimum=0.1, maximum=100_000))),
    Feature("verify", "backup", "백업 검증", "빠지거나 어긋난 항목을 찾아 백업 폴더의 verify.md에 적습니다. 대화 내보내기·첨부 받기가 끝나면 자동으로 실행됩니다.", "verify", options=(
        Option("hash", "받은 파일 해시까지 다시 계산", "flag", "--hash", "자동 검증보다 꼼꼼하지만 오래 걸립니다.", primary=True),)),
    Feature("schedule", "backup", "예약 실행", "매일 정한 시각에 PC를 쓰지 않으면 대화 내보내기(지난번 이후 바뀐 방)를 자동으로 시작합니다.",
            tags=(TAG_SCREEN,), notice=NOTICE_SCHEDULE, schedule=SCHEDULE_PATH),
    Feature("cleanup", "cleanup", "톡클라우드 휴지통 정리",
            "이 PC의 백업에서 조건에 맞는 첨부를 찾습니다. 찾은 목록은 CSV로 저장하거나, 방 하나를 골라 톡클라우드 휴지통으로 옮깁니다.",
            preview=SUGGEST_PATH, review=CLEANUP_PREVIEW_PATH, approve=CLEANUP_APPROVE_PATH, options=(
                Option("room", "방", "room", primary=True),
                Option("kind", "종류", "choice", default="all", primary=True, choices=(Choice("all", "모두"), Choice("files", "파일"), Choice("media", "사진·동영상"))),
                Option("older_than", "이 날짜보다 먼저 올라온 항목", "date", primary=True),
                Option("min_mb", "최소 크기(MB)", "float", primary=True, minimum=0),
                Option("limit", "한 번에 옮길 최대 개수", "int", minimum=1, help="비워 두면 조건에 맞는 항목을 모두 옮깁니다."))),
)

_BY_ID = {f.id: f for f in FEATURES}
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class FeatureError(ValueError):
    """화면에서 보낸 요청이 목록에 없거나 값이 올바르지 않을 때. 메시지는 사용자에게 그대로 보여 준다."""


def get_feature(feature_id: str) -> Feature:
    try:
        return _BY_ID[feature_id]
    except KeyError:
        raise FeatureError("알 수 없는 기능입니다") from None


def _number(opt: Option, raw, cast):
    try:
        value = cast(raw)
    except (TypeError, ValueError):
        raise FeatureError(f"'{opt.label}'에는 숫자를 입력하세요") from None
    if (opt.minimum is not None and value < opt.minimum) or (opt.maximum is not None and value > opt.maximum):
        raise FeatureError(f"'{opt.label}'은 {opt.minimum:g} 이상 {opt.maximum:g} 이하여야 합니다")
    return value


def build_argv(feature: Feature, values: dict) -> list[str]:
    """화면에서 고른 값을 cli 하위 명령의 인자 목록으로 바꾼다. 목록에 없는 키·값은 거부한다. 설정 파일에 저장하는 값(setting)은 인자에 넣지 않는다."""
    if feature.status != READY or not feature.command:
        raise FeatureError("아직 실행할 수 없는 기능입니다")
    unknown = set(values) - {o.key for o in feature.options}
    if unknown:
        raise FeatureError("알 수 없는 설정입니다")
    argv = [feature.command, *feature.fixed_flags]
    options = {o.key: o for o in feature.options}
    for opt in feature.options:
        raw = values.get(opt.key, opt.default)
        blank = raw is None or raw == "" or raw is False
        if opt.show_when:
            controller = options[opt.show_when[0]]
            if values.get(controller.key, controller.default) != opt.show_when[1]:
                if not blank:
                    raise FeatureError(f"'{opt.label}'은 '{next(c.label for c in controller.choices if c.value == opt.show_when[1])}'를 고른 경우에만 쓸 수 있습니다")
                continue
            if blank and opt.required:
                raise FeatureError(f"'{opt.label}'을 입력하세요")
        if opt.kind == "flag":
            if raw is True:
                argv.append(opt.flag)
            elif not blank:
                raise FeatureError(f"'{opt.label}'은 켜거나 끄는 설정입니다")
        elif blank:
            continue
        elif opt.kind == "choice":
            chosen = next((c for c in opt.choices if c.value == raw), None)
            if chosen is None:
                raise FeatureError(f"'{opt.label}'에서 고른 값이 올바르지 않습니다")
            argv += chosen.flags
        elif opt.kind == "date":
            if not isinstance(raw, str) or not _DATE.fullmatch(raw):
                raise FeatureError(f"'{opt.label}'은 YYYY-MM-DD 형식이어야 합니다")
            argv += [opt.flag, raw]
        elif opt.kind in ("int", "float"):
            number = _number(opt, raw, int if opt.kind == "int" else float)
            if not opt.setting:
                argv += [opt.flag, str(number)]
        else:
            raise FeatureError(f"'{opt.label}'은 아직 쓸 수 없습니다")
    return argv


def setting_values(feature: Feature, values: dict) -> dict[str, int]:
    """요청에서 설정 파일에 저장할 값(setting 옵션)을 꺼낸다. build_argv로 검증한 뒤에 부른다."""
    return {o.setting: int(values[o.key]) for o in feature.options if o.setting and values.get(o.key) not in (None, "")}


def public_view(defaults: dict[str, object] | None = None, offer_desktop: bool = False) -> dict:
    """화면에 보낼 기능 목록(JSON으로 바꿀 수 있는 형태). defaults는 setting 옵션의 현재 값(설정 파일에서 읽음). offer_desktop이면 화면 조작 기능의 안내에 분리 데스크톱을 덧붙인다."""
    defaults = defaults or {}

    def opt(o: Option) -> dict:
        return {"key": o.key, "label": o.label, "kind": o.kind, "help": o.help, "default": defaults.get(o.setting, o.default) if o.setting else o.default,
                "min": o.minimum, "max": o.maximum, "primary": o.primary, "warn": o.warn,
                "showWhen": {"key": o.show_when[0], "value": o.show_when[1]} if o.show_when else None,
                "presets": [{"label": n, "days": d} for n, d in o.presets], "lastRange": o.last_range,
                "choices": [{"value": c.value, "label": c.label} for c in o.choices]}

    return {"groups": [{"id": g, "title": t, "steps": s} for g, t, s in GROUPS],
            "features": [{"id": f.id, "group": f.group, "title": f.title, "summary": f.summary, "status": f.status, "tags": [{"text": t, "warn": t in WARN_TAGS} for t in f.tags],
                          "notice": [*f.notice, *([NOTICE_DESKTOP] if offer_desktop and f.needs_screen else [])], "graceful": f.graceful_stop, "screen": f.needs_screen,
                          "preview": f.preview, "review": f.review, "approve": f.approve, "schedule": f.schedule,
                          "options": [opt(o) for o in f.options]} for f in FEATURES]}
