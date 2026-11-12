"""Enter로 방을 열고 창 제목만 읽은 뒤 닫고 다음 행으로 이동하는 순회를 몇 행 시험한다(내보내기·입력 없음).
안읽음 행(맨 위 행 등)을 열면 읽음 처리되므로 시작 행 번호를 인자로 주고, 시험 구간에 안읽음이 없는지 미리 확인한다.
사용: probe_cycle.py <시작 행(0부터)> <행 수>. 제목은 출력하지 않고 글자 수와 중복 여부만 출력한다."""
import ctypes, sys, time
from pywinauto import Desktop, keyboard
sys.stdout.reconfigure(encoding="utf-8")
ctypes.windll.shcore.SetProcessDpiAwareness(2)
start, n = int(sys.argv[1]), int(sys.argv[2])
d = Desktop(backend="uia")
def main_win(): return [x for x in d.windows(class_name="EVA_Window_Dblclk") if x.is_visible() and x.window_text() == "카카오톡"][0]
def focus_list(m):
    m.set_focus(); time.sleep(0.2)
    m.descendants(class_name="EVA_VH_ListControl_Dblclk")[0].set_focus(); time.sleep(0.2)
m = main_win(); focus_list(m)
keyboard.send_keys("{HOME}"); time.sleep(0.3)
keyboard.send_keys("{DOWN}" * start, pause=0.1); time.sleep(0.3)
titles = []
for i in range(n):
    before = {x.handle for x in d.windows(class_name="EVA_Window_Dblclk")}
    keyboard.send_keys("{ENTER}"); time.sleep(1.5)
    new = [x for x in d.windows(class_name="EVA_Window_Dblclk") if x.handle not in before and x.is_visible()]
    if not new: print(i, "새 창 안 열림"); break
    t = new[0].window_text(); titles.append(t); new[0].capture_as_image().crop((0, 0, 380, 130)).save(f"logs/cycle_head_{i}.png")
    ctypes.windll.user32.PostMessageW(new[0].handle, 0x0010, 0, 0); time.sleep(0.8)  # WM_CLOSE
    m = main_win(); focus_list(m); keyboard.send_keys("{DOWN}"); time.sleep(0.3)
    print(i, "title chars", len(t))
print("opened", len(titles), "distinct", len(set(titles)))
