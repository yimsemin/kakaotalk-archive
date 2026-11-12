"""검색 결과 첫 행의 대화방을 열어 '대화 내보내기'로 logs/<출력>.txt에 저장하고 방 창을 닫는다.
사용: export_room.py <제목에 포함돼야 할 문자열> <출력 이름> [행 y]. 검색은 이미 해 둔 상태에서 호출한다.
대화방 입력창에는 입력하지 않는다."""
import ctypes, pathlib, sys, time
from pywinauto import Desktop, mouse, keyboard
sys.stdout.reconfigure(encoding="utf-8")
ctypes.windll.shcore.SetProcessDpiAwareness(2)
expect, out = sys.argv[1], sys.argv[2]
row_y = int(sys.argv[3]) if len(sys.argv) > 3 else 165  # 검색 결과 행의 창 위쪽 기준 y
d = Desktop(backend="uia")
main = [x for x in d.windows(class_name="EVA_Window_Dblclk") if x.is_visible() and x.window_text() == "카카오톡"][0]
before = {x.handle for x in d.windows(class_name="EVA_Window_Dblclk")}
r = main.rectangle()
mouse.double_click(coords=(r.left + 300, r.top + row_y)); time.sleep(2.0)
rooms = [x for x in d.windows(class_name="EVA_Window_Dblclk") if x.handle not in before and x.is_visible()]
if not rooms: sys.exit("방 창이 열리지 않음")
w = rooms[0]; title = w.window_text(); print("opened title length", len(title), "match", expect in title)
if expect not in title:
    w.close(); sys.exit("제목 불일치: 중단")
w.set_focus(); time.sleep(0.5)
keyboard.send_keys("^s"); time.sleep(1.5)  # 대화 내보내기 단축키(메뉴 항목 위치는 방 종류마다 다르고 '나가기'·'모두 삭제'가 가까워 클릭하지 않는다)
target = pathlib.Path(f"logs/{out}.txt").resolve()
keyboard.send_keys("^a"); keyboard.send_keys(str(target), pause=0.02); time.sleep(0.3)
keyboard.send_keys("{ENTER}"); time.sleep(1.5)
print("saved" if target.exists() else "missing")
try: ctypes.windll.user32.PostMessageW(w.handle, 0x0010, 0, 0)  # WM_CLOSE (pywinauto close()는 이 창에서 실패함)
except Exception: pass
