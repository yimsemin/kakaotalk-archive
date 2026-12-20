"""백업 폴더의 위치: 설정에서 읽기, 폴더 바꾸기 계획, 기존 백업 옮기기.

옮기기는 원본을 잃지 않는 순서로 한다. 같은 드라이브는 폴더 이름만 바꾼다. 다른 드라이브는 임시 폴더에 복사해
내용(SHA-256)까지 대조하고, 새 위치를 설정에 저장한 다음에만 원본을 지운다. 그 전에 멈추면 원본과 설정은 그대로다.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .config import ConfigError, load_policy, save_archive_path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ARCHIVE = Path("archive")
SUBFOLDER = "KakaoTalk-Archive"  # 고른 폴더에 다른 파일이 있으면 그 안에 만드는 폴더
STAGING_SUFFIX = ".moving"  # 다른 드라이브로 복사하는 동안 쓰는 임시 폴더(대상 폴더 옆)
STAGING_MARK = "_moving"  # 임시 폴더가 이 도구가 만든 것임을 알리는 표시 파일
MOVE, KEEP = "move", "keep"
MAX_PATH = 259  # Windows에서 긴 경로를 켜지 않았을 때의 한도
_BACKUP_FILES = ("cloud_snapshot.json", "walk_state.json", "sync_state.json", "state.json", "_inbox")
_IGNORED = {"desktop.ini", "thumbs.db", ".ds_store"}
CHUNK = 1 << 20

_PICKER = """
import sys, tkinter
from tkinter import filedialog
root = tkinter.Tk()
root.withdraw()
root.attributes("-topmost", True)
path = filedialog.askdirectory(parent=root, initialdir=sys.argv[1], title="백업 폴더 고르기")
sys.stdout.buffer.write((path or "").encode("utf-8"))
"""


class LocationError(ConfigError):
    """백업 폴더를 쓸 수 없거나 바꿀 수 없을 때. 메시지는 사용자에게 그대로 보여 준다."""


@dataclass(frozen=True)
class Plan:
    current: Path  # 지금 백업 폴더(절대 경로)
    target: Path  # 새 백업 폴더(절대 경로)
    existing_backup: bool  # 새 폴더에 이미 백업이 있는가
    files: int  # 지금 백업의 파일 수
    size: int  # 지금 백업의 바이트
    subfolder: bool  # 고른 폴더 안에 하위 폴더를 만드는가
    move_blocked: str  # 비어 있지 않으면 옮길 수 없는 이유
    warning: str

    @property
    def can_move(self) -> bool:
        return self.files > 0 and not self.existing_backup and not self.move_blocked


def size_text(size: int) -> str:
    for unit, scale in (("GB", 1e9), ("MB", 1e6)):
        if size >= scale:
            return f"{size / scale:.1f} {unit}"
    return f"{size / 1e3:.0f} KB"


def archive_path(config: Path) -> Path:
    """설정의 [archive] path. 상대 경로는 설정 파일이 있는 폴더 기준이고, 없으면 'archive'다.
    사용자가 정한 폴더가 없으면(드라이브를 뺐거나 이름을 바꾼 경우) 빈 폴더에 새로 백업하지 않도록 오류로 알린다."""
    value = _configured(config)
    if not value:
        return DEFAULT_ARCHIVE
    path = config.parent / value  # value가 절대 경로면 그대로 쓰인다
    if not path.is_dir():
        raise LocationError(f"백업 폴더를 찾을 수 없습니다: {path}\n드라이브가 연결되어 있는지 확인하거나 백업 폴더를 다시 지정하세요.")
    return path


def configured_path(config: Path) -> Path:
    """설정이 가리키는 폴더(있는지는 확인하지 않는다)."""
    value = _configured(config)
    return config.parent / value if value else DEFAULT_ARCHIVE


def _configured(config: Path) -> str:
    try:
        return load_policy(config).archive
    except ConfigError:
        raise
    except (OSError, ValueError) as exc:
        raise LocationError(f"{config}를 읽지 못했습니다(형식 오류: {exc}). 파일을 직접 확인하세요") from exc


def _files(root: Path):
    for directory, _, names in os.walk(root, onerror=_raise):
        for name in names:
            yield Path(directory) / name


def _raise(error: OSError) -> None:
    raise error


def _is_empty(path: Path) -> bool:
    return not path.exists() or all(entry.name.lower() in _IGNORED for entry in path.iterdir())


def is_backup(path: Path) -> bool:
    """이 도구의 백업이 들어 있는 폴더인가."""
    return path.is_dir() and (any((path / name).exists() for name in _BACKUP_FILES)
                              or any(next(path.glob(f"*/{name}"), None) for name in ("manifest.json", "attachments.json")))


def _existing_ancestor(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _same_drive(first: Path, second: Path) -> bool:
    return _existing_ancestor(first).stat().st_dev == _existing_ancestor(second).stat().st_dev


def _sync_warning(path: Path) -> str:
    synced = [Path(value) for key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial") if (value := os.environ.get(key))]
    if any(path.is_relative_to(root) for root in synced) or any(p in ("Dropbox", "Google Drive", "iCloudDrive") for p in path.parts):
        return "클라우드와 동기화되는 폴더입니다. 암호화하지 않은 대화와 파일이 함께 올라갑니다."
    return ""


def plan_change(config: Path, chosen: Path, root: Path = ROOT) -> Plan:
    """chosen을 골랐을 때 백업 폴더가 어디가 되고 무엇을 할 수 있는지 정한다(아무것도 바꾸지 않는다)."""
    current = configured_path(config).resolve()
    if not chosen.is_absolute():
        raise LocationError("백업 폴더는 드라이브 문자부터 시작하는 전체 경로로 지정하세요.")
    try:
        target = chosen.resolve()
        if target.exists() and not target.is_dir():
            raise LocationError(f"폴더가 아닙니다: {target}")
        subfolder = False
        if target != current and (target == Path(target.anchor) or not (_is_empty(target) or is_backup(target))):
            target, subfolder = target / SUBFOLDER, True
            if target != current and not (_is_empty(target) or is_backup(target)):
                raise LocationError(f"{target} 폴더에 다른 파일이 있습니다. 비어 있는 폴더를 고르세요.")
        if target == current and current.is_dir():
            raise LocationError("지금 쓰는 백업 폴더와 같습니다.")
        if target != current and (target.is_relative_to(current) or current.is_relative_to(target)):
            raise LocationError("지금 백업 폴더의 안이나 바깥을 감싸는 폴더는 고를 수 없습니다. 다른 폴더를 고르세요.")
        if target.is_relative_to(root) and target != root / DEFAULT_ARCHIVE:
            raise LocationError("프로그램 폴더 안에서는 기본 위치(archive)만 쓸 수 있습니다. 프로그램 폴더 밖을 고르세요.")
        files = size = longest = 0
        if current.is_dir():
            for path in _files(current):
                files += 1
                size += path.stat().st_size
                longest = max(longest, len(str(path.relative_to(current))))
        existing = target != current and is_backup(target)
        blocked = ""
        if files and not existing:
            length = len(str(target)) + 1 + longest
            if sys.platform == "win32" and length > MAX_PATH and length > len(str(current)) + 1 + longest:
                blocked = f"경로가 너무 길어져 옮길 수 없습니다. {length - MAX_PATH}자 이상 짧은 위치를 고르세요."
            elif not _same_drive(current, target) and (free := shutil.disk_usage(_existing_ancestor(target)).free) < size:
                blocked = f"새 위치의 남은 공간({size_text(free)})이 백업 크기({size_text(size)})보다 작아 옮길 수 없습니다."
    except LocationError:
        raise
    except OSError as exc:
        raise LocationError(f"폴더를 확인하지 못했습니다: {exc}") from exc
    return Plan(current, target, existing, files, size, subfolder, blocked, _sync_warning(target))


def _config_value(target: Path, config: Path, root: Path) -> str:
    if target == root / DEFAULT_ARCHIVE and config.resolve().parent == root:
        return str(DEFAULT_ARCHIVE)  # 프로그램 폴더를 통째로 옮겨도 따라가도록 상대 경로로 둔다
    return str(target)


def use_folder(config: Path, plan: Plan, root: Path = ROOT) -> None:
    """파일은 그대로 두고 백업 폴더 위치만 바꾼다."""
    try:
        plan.target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise LocationError(f"폴더를 만들지 못했습니다: {exc}") from exc
    save_archive_path(config, _config_value(plan.target, config, root))


def move_backup(config: Path, plan: Plan, log=print, root: Path = ROOT) -> None:
    """지금 백업을 새 폴더로 옮기고 설정을 바꾼다."""
    if not plan.can_move:
        raise LocationError(plan.move_blocked or ("그 폴더에는 이미 백업이 있어 옮길 수 없습니다." if plan.existing_backup else "옮길 백업이 없습니다."))
    value = _config_value(plan.target, config, root)
    try:
        plan.target.parent.mkdir(parents=True, exist_ok=True)
        if plan.target.exists():
            for entry in plan.target.iterdir():  # 비어 있다고 판단할 때 무시한 시스템 파일
                entry.unlink()
            plan.target.rmdir()
        if _same_drive(plan.current, plan.target):
            _rename_move(config, plan, value)
        else:
            _copy_move(config, plan, value, log)
    except LocationError:
        raise
    except OSError as exc:
        raise LocationError(f"옮기지 못했습니다. 백업은 원래 폴더에 그대로 있습니다: {exc}") from exc
    log(f"백업 폴더를 옮겼습니다: {plan.target}")


def _rename(source: Path, target: Path, wait: float = 60) -> None:
    """안의 파일이 하나라도 열려 있으면 Windows는 폴더 이름을 바꾸지 못한다. 대시보드의 현황 집계가 끝날 만큼 기다린다."""
    deadline = time.time() + wait
    while True:
        try:
            os.rename(source, target)
            return
        except PermissionError:
            if time.time() >= deadline:
                raise LocationError(f"{source} 폴더를 옮길 수 없습니다. 그 폴더나 안의 파일을 연 프로그램(탐색기 창 포함)을 닫고 다시 하세요.") from None
            time.sleep(0.2)


def _rename_move(config: Path, plan: Plan, value: str) -> None:
    _rename(plan.current, plan.target)
    try:
        save_archive_path(config, value)
    except BaseException:
        _rename(plan.target, plan.current)
        raise


def _digest(path: Path) -> bytes:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").digest()


def _copy_checked(source: Path, target: Path) -> None:
    digest = hashlib.sha256()
    with source.open("rb") as reader, target.open("xb") as writer:
        while chunk := reader.read(CHUNK):
            digest.update(chunk)
            writer.write(chunk)
    shutil.copystat(source, target)  # 첨부는 수정 시각이 방에 올라온 시각이다
    if _digest(target) != digest.digest():
        raise LocationError(f"복사한 파일이 원본과 다릅니다: {source}. 백업은 원래 폴더에 그대로 있습니다. 새 드라이브를 확인하세요.")


def _copy_move(config: Path, plan: Plan, value: str, log) -> None:
    staging = plan.target.with_name(plan.target.name + STAGING_SUFFIX)
    if staging.exists():
        if not (staging / STAGING_MARK).exists() and not _is_empty(staging):
            raise LocationError(f"{staging} 폴더가 이미 있습니다. 내용을 확인해 지우거나 옮긴 뒤 다시 하세요.")
        _remove_tree(staging)  # 지난번에 멈춰 남은 복사본(원본은 그대로였다)
    staging.mkdir()
    (staging / STAGING_MARK).touch()
    made = [staging]  # 실패하면 이번에 만든 복사본만 지운다
    try:
        done_files = done_bytes = 0
        shown = 0.0
        log(f"복사를 시작합니다: 파일 {plan.files:,}개, {size_text(plan.size)}")
        for directory, folders, names in os.walk(plan.current, onerror=_raise):
            relative = Path(directory).relative_to(plan.current)
            for name in folders:
                (staging / relative / name).mkdir()
            for name in names:
                source = Path(directory) / name
                _copy_checked(source, staging / relative / name)
                done_files += 1
                done_bytes += source.stat().st_size
                if time.time() - shown >= 3 or done_files == plan.files:
                    shown = time.time()
                    log(f"복사·대조 {done_files:,}/{plan.files:,}개 ({size_text(done_bytes)} / {size_text(plan.size)})")
        (staging / STAGING_MARK).unlink()
        _rename(staging, plan.target)
        made = [plan.target]
        save_archive_path(config, value)
    except BaseException:
        for leftover in made:
            if leftover.exists():
                _remove_tree(leftover)
        raise
    log("복사와 대조를 마쳤습니다. 원래 폴더를 지웁니다.")
    if left := _remove_tree(plan.current):
        log(f"새 폴더를 쓰도록 바꿨지만 원래 폴더에서 {left}개를 지우지 못했습니다. 직접 확인해 지우세요: {plan.current}")


def _remove_tree(path: Path) -> int:
    """폴더를 지우고 지우지 못한 항목 수를 돌려준다."""
    failed = 0
    for directory, folders, names in os.walk(path, topdown=False):
        for name, remove in [(n, os.unlink) for n in names] + [(n, os.rmdir) for n in folders]:
            entry = os.path.join(directory, name)
            try:
                try:
                    remove(entry)
                except PermissionError:  # 읽기 전용
                    os.chmod(entry, stat.S_IWRITE)
                    remove(entry)
            except OSError:
                failed += 1
    try:
        os.rmdir(path)
    except OSError:
        failed += 1
    return failed


def pick_folder(initial: Path) -> Path | None:
    """이 PC의 폴더 선택 창을 연다. 취소하면 None."""
    start = _existing_ancestor(initial.resolve())
    result = subprocess.run([sys.executable, "-c", _PICKER, str(start)], capture_output=True, check=False)
    if result.returncode != 0:
        raise LocationError("폴더 선택 창을 열지 못했습니다. 명령줄의 folder 명령을 쓰세요.")
    chosen = result.stdout.decode("utf-8").strip()
    return Path(chosen) if chosen else None
