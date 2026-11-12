"""카카오톡 PC 창의 UI Automation 트리를 읽기 전용으로 덤프한다 (조작 없음)."""
import sys
from pywinauto import Desktop

MAX_DEPTH = int(sys.argv[1]) if len(sys.argv) > 1 else 6

def dump(el, depth=0):
    if depth > MAX_DEPTH:
        return
    try:
        info = el.element_info
        print("  " * depth + f"{info.control_type} | name={info.name!r} | id={info.automation_id!r} | cls={info.class_name!r}")
        for child in el.children():
            dump(child, depth + 1)
    except Exception as e:
        print("  " * depth + f"<error {e!r}>")

for w in Desktop(backend="uia").windows():
    if "카카오톡" in (w.window_text() or "") or w.class_name().startswith("EVA_"):
        print(f"=== WINDOW {w.window_text()!r} cls={w.class_name()!r} visible={w.is_visible()}")
        dump(w)
