from kakaotalk_archive.naming import attachment_name, folder_name, original_part


def test_folder_name_sanitizes():
    assert folder_name("abc", 'a/b:c?') == "abc_a_b_c_"
    assert folder_name("abc", "CON") == "abc__CON"
    assert folder_name("abc", " . ") == "abc_제목없음"
    assert len(folder_name("x" * 32, "가" * 200)) == 32 + 1 + 60


def test_original_part_reverses_attachment_name():
    assert original_part(attachment_name(1700000000000, "ab12", "계획서.pdf", "pdf")) == "계획서.pdf"
    assert original_part(attachment_name(1700000000000, "ab12", None, "jpg")) == ".jpg"


def test_attachment_name_is_stable_and_safe():
    name = attachment_name(1700000000000, "42", "a/b:c .pdf", "pdf")
    assert name.endswith("_42_a_b_c.pdf") and "/" not in name and ":" not in name
    assert attachment_name(1700000000000, "42", "a/b:c .pdf", "pdf") == name
    assert attachment_name(1700000000000, "7", None, "png").endswith("_7.png")
    assert attachment_name("1700000000000", "42", "a/b:c .pdf", "pdf") == name  # 실제 API는 createdAt을 문자열로 준다
