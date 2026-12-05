"""Process one stream of physical keyboard and mouse shortcuts on Windows."""
import ctypes as C
from ctypes import wintypes as W
from queue import SimpleQueue
from threading import Event, Thread
from time import strftime

from beta_preferences import shortcut_name
from raw_mouse import RawMouse, WM_INPUT
from src.collector.win32 import api, kernel, peek, user

HookProc = C.WINFUNCTYPE(W.LPARAM, C.c_int, W.WPARAM, W.LPARAM)
set_hook = api(user, "SetWindowsHookExW", W.HANDLE, C.c_int, HookProc, W.HMODULE, W.DWORD)
next_hook = api(user, "CallNextHookEx", W.LPARAM, W.HANDLE, C.c_int, W.WPARAM, W.LPARAM)
unhook = api(user, "UnhookWindowsHookEx", W.BOOL, W.HANDLE)
get_message = api(user, "GetMessageW", C.c_int, C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT)
post_message = api(user, "PostThreadMessageW", W.BOOL, W.DWORD, W.UINT, W.WPARAM, W.LPARAM)
get_thread_id = api(kernel, "GetCurrentThreadId", W.DWORD)
get_module = api(kernel, "GetModuleHandleW", W.HMODULE, W.LPCWSTR)
create_window = api(user, "CreateWindowExW", W.HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
                    C.c_int, C.c_int, C.c_int, C.c_int, W.HWND, W.HMENU, W.HINSTANCE, C.c_void_p)
destroy_window = api(user, "DestroyWindow", W.BOOL, W.HWND)
dispatch = api(user, "DispatchMessageW", W.LPARAM, C.POINTER(W.MSG))
MODIFIER_KEYS = {0x11: 2, 0xA2: 2, 0xA3: 2, 0x12: 1, 0xA4: 1, 0xA5: 1, 0x10: 4, 0xA0: 4, 0xA1: 4}


class KeyboardEvent(C.Structure):
    _fields_ = [("vk", W.DWORD), ("scan", W.DWORD), ("flags", W.DWORD),
                ("time", W.DWORD), ("extra", W.WPARAM)]


class MouseEvent(C.Structure):
    _fields_ = [("point", W.POINT), ("button", W.DWORD), ("flags", W.DWORD),
                ("time", W.DWORD), ("extra", W.WPARAM)]


class GlobalShortcut:
    def __init__(self, secondary_bindings=()):
        self.secondary_bindings = secondary_bindings
        self.secondary = None
        self.secondary_name = None
        self.binding = None
        self.capture = None
        self.down = set()
        self.consumed = set()
        self.captured = SimpleQueue()
        self.received = SimpleQueue()
        self.ready, self.shutdown = Event(), Event()
        self.error, self.thread_id = 0, None
        self.raw_window = self.pitch_mouse = None
        self.thread = Thread(target=self.run, name="snow-global-hotkey", daemon=True)
        self.thread.start()

    def bind(self, name, modifiers, vk):
        if not self.ready.wait(1):
            raise TimeoutError
        if self.error:
            return self.error
        keys = (modifiers & 7, vk)
        if self.secondary and self.secondary[1:] == keys:
            return "강제 사망 복구 단축키와 중복됩니다."
        self.binding = name, *keys
        if self.secondary is None:
            for alias, mask, key in self.secondary_bindings:
                if (mask & 7, key) != keys:
                    self.secondary = alias, mask & 7, key
                    self.secondary_name = alias
                    break
        return 0

    def close(self):
        self.stop_pitch_mouse()
        self.shutdown.set()
        if self.thread_id:
            post_message(self.thread_id, 0x0012, 0, 0)

    def start_pitch_mouse(self, hwnd):
        if not self.raw_window:
            raise OSError("수직 마우스 입력 창 준비 실패")
        self.stop_pitch_mouse()
        self.pitch_mouse = RawMouse(self.raw_window, hwnd)
        return self.pitch_mouse

    def stop_pitch_mouse(self, expected=None):
        if expected is not None and self.pitch_mouse is not expected:
            return
        receiver, self.pitch_mouse = self.pitch_mouse, None
        if receiver:
            receiver.close()

    def physical_event(self, vk, down, *, injected=False):
        if injected:
            return False
        if not down:
            self.down.discard(vk)
            consumed = vk in self.consumed
            self.consumed.discard(vk)
            return consumed
        if vk in self.down:
            return vk in self.consumed
        self.down.add(vk)
        if vk in MODIFIER_KEYS:
            return False
        modifiers = 0
        for key in self.down:
            modifiers |= MODIFIER_KEYS.get(key, 0)
        capture = self.capture
        if capture is not None:
            name = None if vk == 0x1B else shortcut_name(modifiers, vk)
            if name is not None or vk == 0x1B:
                self.captured.put((capture, name))
                self.consumed.add(vk)
                return True
            return False
        binding = self.binding
        name = None
        if binding and binding[1:] == (modifiers, vk):
            name = binding[0]
        elif self.secondary and self.secondary[1:] == (modifiers, vk):
            name = self.secondary[0]
        if name:
            self.received.put((name, strftime("%H:%M:%S")))
            # Match RegisterHotKey behavior for ordinary primary shortcuts.
            # Keep reserved emergency F10 visible to GetAsyncKeyState.
            if vk != 0x79:
                self.consumed.add(vk)
                return True
        return False

    def run(self):
        @HookProc
        def keyboard(code, message, pointer):
            if code >= 0:
                event = C.cast(pointer, C.POINTER(KeyboardEvent)).contents
                if message in (0x100, 0x101, 0x104, 0x105) and self.physical_event(
                        event.vk, message in (0x100, 0x104), injected=bool(event.flags & 0x10)):
                    return 1
            return next_hook(None, code, message, pointer)

        @HookProc
        def mouse(code, message, pointer):
            if code >= 0 and message in (0x020B, 0x020C):
                event = C.cast(pointer, C.POINTER(MouseEvent)).contents
                button = event.button >> 16
                if button in (1, 2) and self.physical_event(button+4, message == 0x020B,
                                                            injected=bool(event.flags & 1)):
                    return 1
            return next_hook(None, code, message, pointer)

        msg = W.MSG()
        peek(C.byref(msg), None, 0, 0, 0)
        self.thread_id = get_thread_id()
        hooks = []
        try:
            for kind, callback in ((13, keyboard), (14, mouse)):
                handle = set_hook(kind, callback, get_module(None), 0)
                if not handle:
                    self.error = C.get_last_error() or -1
                    self.secondary_name = None
                    return
                hooks.append(handle)
            self.raw_window = create_window(0, "STATIC", None, 0, 0, 0, 0, 0, -3, None, get_module(None), None)
            self.ready.set()
            while not self.shutdown.is_set() and get_message(C.byref(msg), None, 0, 0) > 0:
                receiver = self.pitch_mouse
                if msg.message == WM_INPUT and msg.hWnd == self.raw_window and receiver:
                    receiver.receive(msg.lParam)
                if msg.hWnd:
                    dispatch(C.byref(msg))
        finally:
            if self.raw_window:
                destroy_window(self.raw_window)
            for handle in reversed(hooks):
                unhook(handle)
            self.ready.set()
