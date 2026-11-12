"""카카오톡 메인 창의 위치·크기·DPI를 읽고 창 이미지를 logs/에 저장한다 (조작 없음)."""
import ctypes, sys
from pywinauto import Desktop
sys.stdout.reconfigure(encoding="utf-8")
ctypes.windll.shcore.SetProcessDpiAwareness(2)
for w in Desktop(backend="uia").windows(class_name="EVA_Window_Dblclk"):
    if not w.is_visible():
        continue
    r = w.rectangle()
    print("title", repr(w.window_text()), "rect", r, "size", r.width(), r.height(),
          "dpi", ctypes.windll.user32.GetDpiForWindow(w.handle))
    w.capture_as_image().save("logs/window.png")
    for c in w.descendants(class_name="EVA_VH_ListControl_Dblclk"):
        print("list", c.rectangle(), c.rectangle().height())
