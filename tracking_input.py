"""Windows input backend for the tracking test."""
import ctypes as C
from ctypes import wintypes as W
from threading import Lock
from time import perf_counter

from clipboard_input import temporary_text
from src.collector.win32 import api, user, client_rect, to_screen, physical_pixels, Window, executable


foreground = api(user, "GetForegroundWindow", W.HWND)
key_state = api(user, "GetAsyncKeyState", C.c_short, C.c_int)
MOVEMENT_KEYS = {"W": 0x11, "A": 0x1E, "S": 0x1F, "D": 0x20}
SCAN_CODES = {**MOVEMENT_KEYS, "Shift": 0x2A, "Ctrl": 0x1D, "V": 0x2F, "Space": 0x39, "Backtick": 0x29,
              **{key: code for code, key in enumerate("1234567890", 2)}}
MODIFIER_KEYS = {"Shift": 0x10, "Ctrl": 0x11, "Alt": 0x12}


def pressed_modifiers():
    return "+".join(name for name, vk in MODIFIER_KEYS.items() if key_state(vk) & 0x8000) or "none"


class Mouse(C.Structure):
    _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("data", W.DWORD),
                ("flags", W.DWORD), ("time", W.DWORD), ("extra", C.c_size_t)]


class Key(C.Structure):
    _fields_ = [("vk", W.WORD), ("scan", W.WORD), ("flags", W.DWORD),
                ("time", W.DWORD), ("extra", C.c_size_t)]


class Payload(C.Union):
    _fields_ = [("mouse", Mouse), ("key", Key)]


class Input(C.Structure):
    _fields_ = [("kind", W.DWORD), ("payload", Payload)]


send = api(user, "SendInput", W.UINT, W.UINT, C.POINTER(Input), C.c_int)
cursor_pos = api(user, "GetPhysicalCursorPos", W.BOOL, C.POINTER(W.POINT))
clip_rect = api(user, "GetClipCursor", W.BOOL, C.POINTER(W.RECT))


class LastInputInfo(C.Structure):
    _fields_ = [("size", W.UINT), ("tick", W.DWORD)]


last_input = api(user, "GetLastInputInfo", W.BOOL, C.POINTER(LastInputInfo))
window_dpi = api(user, "GetDpiForWindow", W.UINT, W.HWND)


class MonitorInfo(C.Structure):
    _fields_ = [("size", W.DWORD), ("monitor", W.RECT), ("work", W.RECT),
                ("flags", W.DWORD), ("device", W.WCHAR * 32)]


monitor_from = api(user, "MonitorFromWindow", W.HANDLE, W.HWND, W.DWORD)
monitor_info = api(user, "GetMonitorInfoW", W.BOOL, W.HANDLE, C.POINTER(MonitorInfo))
gdi = C.WinDLL("gdi32", use_last_error=True)
display_dc = api(gdi, "CreateDCW", W.HDC, W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, C.c_void_p)
device_caps = api(gdi, "GetDeviceCaps", C.c_int, W.HDC, C.c_int)
delete_dc = api(gdi, "DeleteDC", W.BOOL, W.HDC)


class WindowsInput:
    prepare_thread = staticmethod(physical_pixels)

    def __init__(self):
        self.send_lock = Lock()
        self.trace = None
        self.yaw_sum = self.yaw_travel = self.key_downs = self.mouse_downs = 0
        self.display_context = None
        self.last_activity = perf_counter()
        self.idle_window = None
        self.idle_roblox = None
        self.clipboard_hwnd = None

    def clipboard_text(self, value):
        return temporary_text(value, self.clipboard_hwnd)

    def focused_game(self):
        hwnd = foreground()
        if self.idle_window != hwnd:
            self.idle_window = hwnd
            self.idle_roblox = hwnd if (hwnd and Window.roblox_title(hwnd) and
                                       executable(hwnd) in {"robloxplayerbeta.exe", "windows10universal.exe"}) else None
        return self.idle_roblox

    def input_timestamp(self):
        info = LastInputInfo(size=C.sizeof(LastInputInfo))
        return info.tick if last_input(C.byref(info)) else None

    def space_active(self):
        return bool(key_state(0x20) & 0x8000)

    def emergency_pressed(self):
        return bool(key_state(0x79) & 0x8000)

    def cursor_confined(self):
        clip = W.RECT()
        return bool(clip_rect(C.byref(clip)) and clip.right-clip.left <= 4 and clip.bottom-clip.top <= 4)

    def client_cursor(self, hwnd):
        pos, origin = W.POINT(), W.POINT()
        if cursor_pos(C.byref(pos)) and to_screen(hwnd, C.byref(origin)):
            return pos.x-origin.x, pos.y-origin.y

    def sample_cursor(self, hwnd, size, phase):
        point = self.client_cursor(hwnd)
        if self.trace:
            monitor = monitor_from(hwnd, 2)
            context = (hwnd, monitor, size, window_dpi(hwnd))
            if self.display_context != context:
                self.display_context = context
                info = MonitorInfo(size=C.sizeof(MonitorInfo))
                if monitor_info(monitor, C.byref(info)):
                    dc = display_dc("DISPLAY", info.device, None, None)
                    if dc:
                        try:
                            self.trace("display=%s pixels=%dx%d reported_hz=%d client=%s dpi=%d",
                                       info.device, device_caps(dc, 8), device_caps(dc, 10),
                                       device_caps(dc, 116), size, context[-1])
                        finally:
                            delete_dc(dc)
            clip = W.RECT()
            bounds = (clip.left, clip.top, clip.right, clip.bottom) if clip_rect(C.byref(clip)) else None
            self.trace("cursor phase=%s client=%s size=%s dpi=%d clip=%s yaw_counts=%d yaw_abs=%d key_downs=%d clicks=%d modifiers=%s",
                       phase, point, size, context[-1], bounds, self.yaw_sum, self.yaw_travel,
                       self.key_downs, self.mouse_downs, pressed_modifiers())
        return point

    def popup_move(self, hwnd, point, size):
        rect, origin = W.RECT(), W.POINT()
        if (not self.focused(hwnd) or not client_rect(hwnd, C.byref(rect)) or
                (rect.right, rect.bottom) != size or not to_screen(hwnd, C.byref(origin))):
            raise OSError("팝업 클릭 전 창 위치·크기 확인 실패")
        x, y = point
        if not (0 <= x < size[0] and 0 <= y < size[1]):
            raise OSError("팝업 닫기 좌표 범위 오류")
        left, top, width, height = [user.GetSystemMetrics(i) for i in (76, 77, 78, 79)]
        px, py = origin.x+x-left, origin.y+y-top
        if not (0 <= px < width and 0 <= py < height):
            raise OSError("팝업 닫기 좌표가 화면 밖에 있음")
        dx, dy = min(65535, (px*65536+32768)//width), min(65535, (py*65536+32768)//height)
        self.emit(Input(0, Payload(mouse=Mouse(dx, dy, 0, 0xE001, 0, 0))), "popup-absolute", x, y)

    def focused(self, hwnd):
        return bool(hwnd) and foreground() == hwnd

    def manual_movement(self, held):
        return any(key not in held and key_state(ord(key)) & 0x8000 for key in MOVEMENT_KEYS)

    def modifier_active(self):
        return any(key_state(vk) & 0x8000 for vk in MODIFIER_KEYS.values())

    def emit(self, event, kind, *values):
        with self.send_lock:
            modifiers = pressed_modifiers() if self.trace else None
            C.set_last_error(0)
            if send(1, C.byref(event), C.sizeof(event)) != 1:
                error = C.get_last_error()
                if self.trace:
                    self.trace("input failed kind=%s values=%s error=%d modifiers=%s",
                               kind, values, error, modifiers)
                raise OSError(f"Windows 입력 전송 실패 ({error})")
            if self.trace:
                self.trace("input sent kind=%s values=%s modifiers=%s", kind, values, modifiers)
            if kind in ("yaw", "pitch", "popup-absolute") or "down" in values:
                self.last_activity = perf_counter()

    def yaw(self, hwnd, counts):
        if not self.focused(hwnd):
            raise OSError("Roblox 포커스 상실")
        self.emit(Input(0, Payload(mouse=Mouse(counts, 0, 0, 1, 0, 0))), "yaw", counts, 0)
        self.yaw_sum += counts
        self.yaw_travel += abs(counts)

    def pitch(self, hwnd, counts):
        if not self.focused(hwnd):
            raise OSError("Roblox 포커스 상실")
        self.emit(Input(0, Payload(mouse=Mouse(0, counts, 0, 1, 0, 0))), "pitch", 0, counts)

    def key(self, hwnd, key, down):
        if down and not self.focused(hwnd):
            raise OSError("Roblox 포커스 상실")
        flags = 0x8 | (0 if down else 0x2)
        self.emit(Input(1, Payload(key=Key(0, SCAN_CODES[key], flags, 0, 0))),
                  "key", key, "down" if down else "up", hex(SCAN_CODES[key]))
        self.key_downs += int(down)

    def left_button(self, hwnd, _button, down):
        if down and not self.focused(hwnd):
            raise OSError("Roblox 포커스 상실")
        self.emit(Input(0, Payload(mouse=Mouse(0, 0, 0, 0x2 if down else 0x4, 0, 0))),
                  "mouse", "left", "down" if down else "up")
        self.mouse_downs += int(down)

