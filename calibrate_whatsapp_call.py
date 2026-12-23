import ctypes, json, sys
from ctypes import wintypes
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR))
import jarvis_whatsapp_call as wa
from jarvis_config import CONFIG_DIR

user32 = ctypes.windll.user32

def get_cursor():
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)

hwnd, rect = wa._win32_find_whatsapp_hwnd(wait_sec=5.0)
if not hwnd:
    print("[ERROR] Open any chat in WhatsApp Desktop first, then re-run.")
    sys.exit(1)

wl, wt, wr, wb = rect
print(f"WhatsApp window detected: left={wl}, top={wt}, right={wr}, bottom={wb}")
mode = input("Does your WhatsApp chat header have ONE combined 'Call' button? (y/n) [n]: ").strip().lower()
cfg = {}

if mode == "y":
    input("1) Hover mouse over the combined CALL icon (top-right) and press ENTER...")
    x, y = get_cursor()
    cfg["dropdown"] = {"dx_from_right": wr - x, "dy_from_top": y - wt}
    print(f"   Saved dropdown offset: dx={wr - x}, dy={y - wt}")
    input("2) Click that Call icon to open its menu, hover over VIDEO CALL, and press ENTER...")
    vx, vy = get_cursor()
    cfg["video"] = {"dx_from_right": wr - vx, "dy_from_top": vy - wt, "needs_dropdown": True}
    print(f"   Saved video offset: dx={wr - vx}, dy={vy - wt}")
    input("3) Hover over VOICE CALL in that menu and press ENTER...")
    ax, ay = get_cursor()
    cfg["voice"] = {"dx_from_right": wr - ax, "dy_from_top": ay - wt, "needs_dropdown": True}
    print(f"   Saved voice offset: dx={wr - ax}, dy={ay - wt}")
else:
    input("1) Hover mouse over the VIDEO CALL icon (top-right of chat) and press ENTER...")
    vx, vy = get_cursor()
    cfg["video"] = {"dx_from_right": wr - vx, "dy_from_top": vy - wt, "needs_dropdown": False}
    print(f"   Saved video offset: dx={wr - vx}, dy={vy - wt}")
    input("2) Hover mouse over the VOICE CALL icon (top-right of chat) and press ENTER...")
    ax, ay = get_cursor()
    cfg["voice"] = {"dx_from_right": wr - ax, "dy_from_top": ay - wt, "needs_dropdown": False}
    print(f"   Saved voice offset: dx={wr - ax}, dy={ay - wt}")

out_path = CONFIG_DIR / "whatsapp_call_coords.json"
out_path.parent.mkdir(parents=True, exist_ok=True)
out_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
print("[OK] Saved calibration to", out_path)
