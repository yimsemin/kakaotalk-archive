"""헤더 아이콘은 창 크기와 무관하게 '오른쪽 위 모서리로부터 고정 거리'에 있다는 가설을 검증한다.
비율이 아니라 (오른쪽 가장자리 - dx, 왼쪽 위 + dy) 고정 오프셋으로 검색 아이콘을 누른다. Enter 없음."""
import ctypes, sys, time
from pywinauto import Desktop, mouse, keyboard
sys.stdout.reconfigure(encoding="utf-8")
ctypes.windll.shcore.SetProcessDpiAwareness(2)
query = sys.argv[1]
w = [x for x in Desktop(backend="uia").windows(class_name="EVA_Window_Dblclk") if x.is_visible() and x.window_text() == "카카오톡"][0]
r = w.rectangle()
print("window rect", r, r.width(), r.height())
# 392x884 기준 실측: 검색 아이콘은 오른쪽 가장자리로부터 111px, 위쪽 가장자리로부터 55px
dx_from_right = 392 - 281
dy_from_top = 55
x = r.right - dx_from_right
y = r.top + dy_from_top
print("click at", x, y)
mouse.click(coords=(x, y)); time.sleep(0.6)
keyboard.send_keys(query.replace("(", "{(}").replace(")", "{)}"), with_spaces=True, pause=0.05); time.sleep(1.0)
w.capture_as_image().save("logs/search_fixed_offset.png")
