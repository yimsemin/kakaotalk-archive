"""`status --json`: 에이전트·스크립트가 백업의 최신 정도와 사용자가 해야 할 일을 읽는 상태. 규격은 docs/agent-interface.md.

카카오톡·톡클라우드에는 접속하지 않고 백업 폴더의 기록 파일만 읽는다(읽기 전용).
"""
from __future__ import annotations

import tomllib
from datetime import datetime, timezone
from pathlib import Path

from .config import load_policy
from .control import LOGIN_CODE, PROGRESS_FILE
from .joblog import JOB_FILE, LOG_FILE
from .jsonio import read_json
from .verify import SUMMARY_FILE

SCHEMA = 1
SUPPORTED_SCHEMAS = (1,)  # status --json --schema N으로 받을 수 있는 번호. 새 번호를 내면 이전 번호는 호환 정책(docs/agent-interface.md)의 기간 동안 남긴다
# 이 프로그램이 지원하는 기능 이름. 이 출력을 읽는 프로그램은 필드 유무로 추측하지 않고 이 목록으로 판단한다. 이름은 바꾸거나 빼지 않고 더하기만 한다
CAPABILITIES = ("status", "refresh", "desktop_run", "job", "log_file", "precautions", "needs_user_kind", "verify", "suggest_list", "cleanup_list", "cleanup_approve", "dashboard_ping", "refresh_files", "refresh_read_unread")
JOB_STALE = 180  # 작업 기록이 이 시간(초) 넘게 갱신되지 않으면 비정상 종료로 본다(refresh는 30초마다 갱신)
JOB_FRESH = 900  # 분리 데스크톱 기록이 이 시간(초) 안에 갱신되었을 때만 사용자 대기로 본다
TOOL = "kakaotalk-archive"
ROOT = Path(__file__).resolve().parent.parent


def _version() -> str:
    try:
        return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return "unknown"


def _utc(value: datetime | None) -> str | None:
    """시각을 UTC ISO 8601(Z)로 맞춘다. 시간대가 없으면 이 PC의 시간대로 본다."""
    if value is None:
        return None
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _parse(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def _mtime(path: Path) -> str | None:
    return _utc(datetime.fromtimestamp(path.stat().st_mtime)) if path.exists() else None


def _need(code: str, message: str, kind: str = "other", since: str | None = None) -> dict:
    """kind: login | enter | password | approve | other. since가 있는 항목은 지금 사용자의 행동을 기다리는 중이다."""
    return {"code": code, "message": message, "kind": kind, "since": since}


STAGE_LABELS = {"walk": "방 목록 내보내기", "unread": "안읽은 방 읽기", "search": "카카오톡 검색 확인", "download": "첨부 받기"}
DESKTOP_STATES = {"waiting_user": ("waiting_user", "분리 데스크톱 열기(사용자 확인)"), "opening": ("waiting_user", "분리 데스크톱 연결"),
                  "running": ("running", "분리 데스크톱에서 백업"), "finished": ("finished", "분리 데스크톱 백업 끝남"), "failed": ("failed", "분리 데스크톱 백업 실패")}


def _age(stamp: str | None) -> float:
    when = _parse(stamp)
    return (datetime.now().astimezone() - when).total_seconds() if when else float("inf")


def _public_job(raw: dict, **extra) -> dict:
    keys = ("id", "kind", "state", "stage", "stage_label", "done", "total", "unit", "started_at", "updated_at", "message")
    active = raw.get("active_stages")
    return {**{k: raw.get(k) for k in keys}, "exit_code": raw.get("exit_code"),
            "active_stages": active if active is not None else ([raw["stage"]] if raw.get("stage") and raw.get("state") in ("running", "waiting_user") else []), **extra}


def build_job(archive: Path) -> tuple[dict | None, list[dict]]:
    """지금(또는 마지막) 작업과 지금 사용자의 행동을 기다리는 항목. refresh의 기록이 진행 중이면 그것을, 아니면 가장 최근에 갱신된 기록을 쓴다."""
    refresh = read_json(archive / JOB_FILE)
    if refresh:
        if refresh.get("state") in ("running", "waiting_user") and _age(refresh.get("updated_at")) > JOB_STALE:
            refresh = {**refresh, "state": "failed", "waiting": [], "message": "작업 기록이 멈췄습니다(프로그램이 비정상으로 끝난 것으로 보입니다)."}
        if refresh.get("state") in ("running", "waiting_user"):
            waits = [_need(w["code"], w["message"], w.get("kind", "other"), w.get("since")) for w in refresh.get("waiting", [])]
            return _public_job(refresh, started_at=_utc(_parse(refresh.get("started_at"))), updated_at=_utc(_parse(refresh.get("updated_at")))), waits
    candidates = []
    if refresh:
        candidates.append((refresh.get("updated_at"), _public_job(refresh, started_at=_utc(_parse(refresh.get("started_at"))), updated_at=_utc(_parse(refresh.get("updated_at"))))))
    desktop = read_json(archive / "desktop_job.json")
    if desktop.get("state") in DESKTOP_STATES:
        state, label = DESKTOP_STATES[desktop["state"]]
        code = desktop.get("exitCode")
        if desktop["state"] == "opening" and desktop.get("savedPassword"):
            state = "running"  # 저장한 암호로 연결하는 중이라 사용자를 기다리지 않는다
        if state == "finished" and code not in (None, 0, 1):
            state = "failed"
        candidates.append((desktop.get("updatedAt"), _public_job({"id": None, "kind": "desktop_run", "state": state, "stage": desktop["state"], "stage_label": label,
                                                                 "updated_at": _utc(_parse(desktop.get("updatedAt"))), "message": desktop.get("message"), "exit_code": code})))
    progress = read_json(archive / PROGRESS_FILE)
    if progress.get("command"):
        running = progress.get("state") == "running"
        code = progress.get("exitCode")
        kind = (progress.get("outcome") or {}).get("kind")
        state = ("running" if _age(progress.get("updatedAt")) < 600 else "failed") if running else "stopped" if kind == "stopped" else "failed" if code in (2, 3) else "finished"
        phase = progress.get("phase") or ""
        done = total = unit = None
        if progress["command"] == "download":
            info = progress.get("download") or {}
            done, total, unit = info.get("checked"), info.get("total"), "방×종류"
        elif progress["command"] == "run":
            walk = (progress.get("phases") or {}).get("walk") or {}
            done, unit = walk.get("rows"), "방"
        candidates.append((progress.get("updatedAt"), _public_job({"id": None, "kind": progress["command"], "state": state, "stage": phase, "stage_label": STAGE_LABELS.get(phase, phase),
                                                                  "done": done, "total": total, "unit": unit, "started_at": _utc(_parse(progress.get("startedAt"))),
                                                                  "updated_at": _utc(_parse(progress.get("updatedAt"))), "message": (progress.get("outcome") or {}).get("text"), "exit_code": code})))
    if not candidates:
        return None, []
    return max(candidates, key=lambda c: _parse(c[0]) or datetime.min.replace(tzinfo=timezone.utc))[1], []


def collect_agent_status(archive: Path, config: Path) -> dict:
    archive = archive.resolve()
    exists = archive.is_dir()
    status: dict = {
        "schema": SCHEMA, "tool": TOOL, "version": _version(), "configured": exists,
        "entry": str(archive / "index.md") if (archive / "index.md").exists() else None,
        "archive_dir": str(archive), "archive_exists": exists,
        "last_success_at": None, "last_run": None, "needs_user": [], "notes": [],
        "steps": {"snapshot_at": None, "download_at": None, "verify_at": None, "covered_through": None},
        "verify": None, "desktop_job": None, "job": None, "log_file": None, "capabilities": list(CAPABILITIES), "precautions": [], "option_precautions": {}, "refresh_method": None, "pending_exports": 0, "cleanup_allowed_rooms": len(load_policy(config).cleanup_allow),
    }
    need = status["needs_user"]
    if not exists:
        need.append(_need("archive_missing", "백업 폴더를 찾을 수 없습니다. 드라이브 연결이나 백업 폴더 설정을 확인하세요."))
        return status

    walk = read_json(archive / "walk_state.json")
    covered = _parse(walk.get("coveredThrough"))
    last = walk.get("lastRun")
    status["last_success_at"] = _utc(covered)  # 마지막으로 목록 끝까지 순회를 마친 run의 시작 시각. 이 시각 이전에 바뀐 방은 확인했다
    status["steps"] = {"snapshot_at": _mtime(archive / "cloud_snapshot.json"), "download_at": _mtime(archive / "sync_state.json"),
                       "verify_at": _mtime(archive / SUMMARY_FILE), "covered_through": _utc(covered)}
    job = read_json(archive / "desktop_job.json")  # `desktop --run`이 쓴 기록(분리 데스크톱에서 백업 중인지)
    if job.get("state"):
        status["desktop_job"] = {"state": job["state"], "updated_at": _utc(_parse(job.get("updatedAt"))), "exit_code": job.get("exitCode"), "message": job.get("message")}
        updated = _parse(job.get("updatedAt"))
        fresh = updated is not None and (datetime.now().astimezone() - updated).total_seconds() < JOB_FRESH
        if job["state"] == "waiting_user" and fresh:
            need.append(_need("desktop_waiting_user", "분리 데스크톱을 열려면 검은 창에서 Enter를 누르세요." + ("" if job.get("savedPassword") else " 이어서 분리 데스크톱 창이 뜨면 Windows 암호를 입력합니다."), "enter", job.get("updatedAt")))
        elif job["state"] == "opening" and fresh and not job.get("savedPassword"):
            need.append(_need("desktop_waiting_password", "분리 데스크톱 창에서 Windows 암호를 입력하세요.", "password", job.get("updatedAt")))
    progress = read_json(archive / PROGRESS_FILE)
    progress = progress if progress.get("command") == "run" else {}  # 진행 기록은 download 등도 덮어쓴다. run의 것만 쓴다
    if last:
        failed = len(last.get("failed", [])) + last.get("unopened", 0)
        stopped = bool(last.get("stopped", False))
        unfinished = progress.get("state") == "running"  # 실행 중이거나 비정상으로 끝나 '끝' 기록이 없다
        exit_code = progress.get("exitCode") if progress.get("state") == "finished" else None
        outcome = (progress.get("outcome") or {}).get("kind")
        ok = not stopped and failed == 0 and not unfinished and exit_code in (None, 0)
        error = "stopped" if stopped else "rooms_failed" if failed else "unfinished" if unfinished else "exit_code" if not ok else None
        status["last_run"] = {"at": _utc(_parse(last.get("startedAt"))), "ok": ok, "error": error, "failed_rooms": failed,
                              "exit_code": exit_code, "outcome": outcome}
        if progress.get("state") == "finished" and (progress.get("outcome") or {}).get("code") == LOGIN_CODE:
            status["last_run"]["error"] = LOGIN_CODE
            need.append(_need(LOGIN_CODE, "카카오톡에 로그인되어 있지 않아 지난 내보내기를 하지 못했습니다. 내보낸 화면(분리 데스크톱에서 실행했으면 분리 데스크톱)의 카카오톡에 로그인하고 다시 실행하세요.", "login"))
        elif unfinished:
            need.append(_need("run_unfinished", "지난 run이 끝났다는 기록이 없습니다. 아직 실행 중이거나 중간에 끊겼습니다. 실행 중이 아니면 같은 구간을 다시 내보내세요."))
        elif not ok:
            what = ("중간에 멈췄습니다" if stopped else "") + (" " if stopped and failed else "") + (f"방 {failed}곳을 내보내지 못했습니다" if failed else "")
            need.append(_need("last_run_incomplete", f"지난 내보내기가 {what or f'비정상으로 끝났습니다(종료 코드 {exit_code})'}. 같은 구간을 다시 내보내세요."))
    else:
        need.append(_need("no_export_yet", "아직 대화를 내보낸 기록이 없습니다."))
    pending_walk = walk.get("pending")
    if pending_walk:
        status["notes"].append({"code": "walk_cut", "message": "중단된 내보내기가 비워 둔 구간이 있습니다." + (" 열지 않은 안읽은 방은 백업에 없습니다." if pending_walk.get("unreadLeft") else "")})

    status["job"], waits = build_job(archive)
    known = {n["code"] for n in need}
    need += [w for w in waits if w["code"] not in known]  # refresh가 기다리는 로그인·Enter. 끝나면 사라진다
    if status["job"] and status["job"]["state"] == "running" and any(n.get("since") for n in need):
        status["job"]["state"] = "waiting_user"  # 분리 데스크톱의 Enter·암호처럼 다른 기록이 기다리는 중이어도 작업은 사용자를 기다리는 상태다
    if (archive / LOG_FILE).exists():
        status["log_file"] = str(archive / LOG_FILE)
    from .refresh import choose_method, precautions

    status["refresh_method"] = choose_method("auto")
    status["precautions"] = precautions(status["refresh_method"])  # 기본(대화와 파일, 안읽은 방은 열지 않음) 기준
    status["option_precautions"] = {"read_unread": [p for p in precautions(status["refresh_method"], "full", True) if p not in status["precautions"]]}  # --read-unread를 켜면 더해지는 주의

    inbox = archive / "_inbox"
    pending = len(list(inbox.glob("*.txt"))) if inbox.is_dir() else 0
    status["pending_exports"] = pending
    if pending:
        need.append(_need("pending_exports", f"내보냈지만 백업에 저장하지 않은 대화가 {pending}개 있습니다. process나 다음 run이 저장합니다."))

    try:
        verify = read_json(archive / SUMMARY_FILE) or None
    except (OSError, ValueError):
        verify = None
    if verify:
        status["verify"] = {k: verify.get(k) for k in ("rooms", "ok", "suspect", "undecidable")}
        if verify.get("suspect"):
            status["notes"].append({"code": "verify_suspect", "message": f"검증에서 의심 방이 {verify['suspect']}곳 있습니다. verify.md를 확인하세요."})
    return status
