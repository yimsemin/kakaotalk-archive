"""목록을 키보드(Home, Down)로 끝까지 걸으며 행 수와 안읽음 배지 수를 센다. 방을 열지 않는다(Enter 없음).
선택 행은 회색 띠(왼쪽 목록 오른쪽 가장자리 열)로, 안읽음은 띠 오른쪽의 주황 원으로 판별한다. 제목·메시지는 저장하지 않는다."""
import ctypes, hashlib, sys, time
from pywinauto import Desktop, mouse, keyboard
sys.stdout.reconfigure(encoding="utf-8")
ctypes.windll.shcore.SetProcessDpiAwareness(2)
limit = int(sys.argv[1]) if len(sys.argv) > 1 else 400
w = [x for x in Desktop(backend="uia").windows(class_name="EVA_Window_Dblclk") if x.is_visible() and x.window_text() == "카카오톡"][0]
r = w.rectangle()
mouse.click(coords=(r.left + 300, r.top + 140)); time.sleep(0.3)
keyboard.send_keys("{HOME}"); time.sleep(0.3)
mouse.move(coords=(r.left + 30, r.top + 700))  # 호버 띠가 생기지 않게 목록 밖(왼쪽 아이콘 칼럼)으로 치운다
def band(img):
    px = img.load(); W, H = img.size
    ys = [y for y in range(110, 800) if abs(px[640, y][0] - 235) <= 6 and abs(px[640, y][1] - 235) <= 6 and abs(px[640, y][2] - 235) <= 6]
    if not ys: return None
    return ys[0], ys[-1]
def unread(img, b):
    px = img.load()
    for y in range(b[0], b[1] + 1):
        for x in range(590, 650):
            R, G, B = px[x, y][:3]
            if R > 230 and 60 < G < 120 and B < 90: return True
    return False
rows, prev_fp, seen, bys = [], None, {}, []
for i in range(limit):
    img = w.capture_as_image(); b = band(img)
    if b is None: print("선택 띠를 찾지 못함", i); break
    fp = hashlib.md5(img.crop((66, b[0], 650, b[1] + 1)).tobytes()).hexdigest()
    if fp == prev_fp: print('same as previous at', i); break          # 더 내려가지 않음 = 마지막 행
    if fp in seen and 'dup' not in globals(): dup = (i, seen[fp]); print('repeat of earlier row: step', i, 'first seen', seen[fp])
    seen.setdefault(fp, i); bys.append(b[0])
    rows.append(unread(img, b)); prev_fp = fp
    keyboard.send_keys("{DOWN}"); time.sleep(0.25)
print("distinct", len(seen), "last band y", bys[-5:])
print("rows", len(rows), "unread", sum(rows), "first_unread_idx", [i for i, u in enumerate(rows) if u][:10])
