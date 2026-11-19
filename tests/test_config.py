import pytest

from kakaotalk_archive.config import ConfigError, Policy, load_policy, save_pinned_rows


def write(tmp_path, text):
    cfg = tmp_path / "config.toml"
    cfg.write_text(text, encoding="utf-8")
    return cfg


def test_policy_exclude_and_allow():
    assert not Policy(exclude={"x"}).includes("x") and Policy(exclude={"x"}).includes("y")
    assert Policy("allow", allow={"x"}).includes("x") and not Policy("allow").includes("y")


def test_load_policy_reads_all_sections(tmp_path):
    cfg = write(tmp_path, '[backup]\nmode = "allow"\nallow = ["a"]\n\n[match]\n"pc-abc" = "c1"\n"pc-def" = "none"\n\n[walk]\npinned_rows = 2\n')
    assert load_policy(tmp_path / "none.toml") == Policy()  # 설정 파일이 없으면 기본값
    policy = load_policy(cfg)
    assert policy.mode == "allow" and policy.allow == {"a"} and policy.pinned_rows == 2
    assert policy.match == {"pc-abc": "c1", "pc-def": "none"}


@pytest.mark.parametrize("text, hint", [
    ('[backup]\nmod = "all"\n', "알 수 없는 키"),  # 오타
    ('[backup]\nmode = "everything"\n', "mode"),
    ('[walk]\npinned_rows = -1\n', "pinned_rows"),
])
def test_invalid_config_is_reported_not_ignored(tmp_path, text, hint):
    with pytest.raises(ConfigError, match=hint):
        load_policy(write(tmp_path, text))


def test_example_config_is_valid():
    from pathlib import Path

    assert load_policy(Path(__file__).parent.parent / "config.example.toml") == Policy()


def test_unrelated_sections_are_ignored(tmp_path):
    cfg = write(tmp_path, '[[rooms]]\nname = "예전 시험 방"\n\n[walk]\npinned_rows = 1\n')
    assert load_policy(cfg).pinned_rows == 1


def test_cleanup_allow_is_read_and_validated(tmp_path):
    assert load_policy(write(tmp_path, '[cleanup]\nallow = ["r1"]\n')).cleanup_allow == {"r1"}
    with pytest.raises(ConfigError, match="알 수 없는 키"):
        load_policy(write(tmp_path, '[cleanup]\nallw = ["r1"]\n'))


def test_save_pinned_rows_keeps_the_rest_of_the_file_and_creates_what_is_missing(tmp_path):
    path = tmp_path / "config.toml"
    save_pinned_rows(path, 2)  # 파일이 없으면 만든다
    assert load_policy(path).pinned_rows == 2

    path.write_text('[backup]\nmode = "allow"\n\n[walk]\npinned_rows = 0   # 고정한 방\n\n[cleanup]\nallow = ["a"]\n', encoding="utf-8")
    save_pinned_rows(path, 3)
    assert path.read_text(encoding="utf-8") == '[backup]\nmode = "allow"\n\n[walk]\npinned_rows = 3   # 고정한 방\n\n[cleanup]\nallow = ["a"]\n'

    path.write_text('[backup]\nmode = "all"\n[walk]\n', encoding="utf-8")  # 섹션만 있고 키가 없을 때
    save_pinned_rows(path, 1)
    assert load_policy(path).pinned_rows == 1 and load_policy(path).mode == "all"

    path.write_text("[backup\n", encoding="utf-8")  # 깨진 파일은 덮어쓰지 않는다
    with pytest.raises(ConfigError):
        save_pinned_rows(path, 1)
    assert path.read_text(encoding="utf-8") == "[backup\n"
