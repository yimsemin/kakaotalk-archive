import re
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs"
CODE = r"[A-Z][1-9]\d*"
FEATURE_ROW = re.compile(
    rf"^\| (?P<code>{CODE}|\[{CODE}\]\(#[^)]+\)) \| (?P<name>[^|]+?) \| .*? \| (?P<status>[^|]+?) \|$",
    re.MULTILINE,
)


def roadmap_features(roadmap):
    table = roadmap.split("## 기능표\n", 1)[1].split("\n## ", 1)[0]
    return [(re.search(CODE, row["code"])[0], row["name"], row["status"]) for row in FEATURE_ROW.finditer(table)]


def test_verification_lists_every_available_feature_in_roadmap_order():
    roadmap = (DOCS / "roadmap.md").read_text(encoding="utf-8")
    verification = (DOCS / "verification.md").read_text(encoding="utf-8")
    features = roadmap_features(roadmap)
    assert features
    assert len({code for code, _, _ in features}) == len(features)
    assert all(status in {"제공", "일부 제공", "계획"} for _, _, status in features)

    rows = re.findall(rf"^\| ({CODE}) ([^|]+?) \|", verification, re.MULTILINE)
    assert rows == [(code, name) for code, name, status in features if status != "계획"]


def test_remaining_work_uses_roadmap_codes_and_names():
    roadmap = (DOCS / "roadmap.md").read_text(encoding="utf-8")
    features = roadmap_features(roadmap)
    names = {code: name for code, name, _ in features}
    remaining = roadmap.split("## 남은 일\n", 1)[1].split("\n## ", 1)[0]
    headings = re.findall(rf"^### ({CODE}) (.+)$", remaining, re.MULTILINE)
    assert all(names.get(code) == name for code, name in headings)
    assert {(code, name) for code, name, status in features if status != "제공"} <= set(headings)
