"""Relative hardware mouse movement while Roblox has focus."""
import ctypes as C
from ctypes import wintypes as W
from threading import Lock

from src.collector.win32 import api, user
from tracking_input import foreground

WM_INPUT = 0x00FF


class Device(C.Structure):
    _fields_ = [("page", W.USHORT), ("usage", W.USHORT), ("flags", W.DWORD), ("window", W.HWND)]


class Header(C.Structure):
    _fields_ = [("kind", W.DWORD), ("size", W.DWORD), ("device", W.HANDLE), ("param", W.WPARAM)]


class MouseData(C.Structure):
    _fields_ = [("flags", W.USHORT), ("buttons", W.ULONG), ("raw_buttons", W.ULONG),
                ("x", W.LONG), ("y", W.LONG), ("extra", W.ULONG)]


class RawInput(C.Structure):
    _fields_ = [("header", Header), ("mouse", MouseData)]


register_raw = api(user, "RegisterRawInputDevices", W.BOOL, C.POINTER(Device), W.UINT, W.UINT)
get_raw = api(user, "GetRawInputData", W.UINT, W.HANDLE, W.UINT, C.c_void_p, C.POINTER(W.UINT), W.UINT)


class RawMouse:
    def __init__(self, window, game):
        self.game = game
        self.lock = Lock()
        self.recording = True
        self.counts = 0
        device = Device(1, 2, 0x100, window)  # RIDEV_INPUTSINK, including while Tk has no focus.
        if not register_raw(C.byref(device), 1, C.sizeof(device)):
            raise OSError("수직 마우스 원시 입력 등록 실패")

    def receive(self, handle):
        value = RawInput()
        size = W.UINT(C.sizeof(value))
        result = get_raw(handle, 0x10000003, C.byref(value), C.byref(size), C.sizeof(Header))
        if (result == C.sizeof(value) and value.header.kind == 0 and value.header.device
                and not value.mouse.flags & 1 and value.mouse.y):
            self.add(value.mouse.y)

    def add(self, delta):
        with self.lock:
            if self.recording and foreground() == self.game:
                self.counts += delta

    def snapshot(self):
        with self.lock:
            return self.counts

    def close(self):
        with self.lock:
            self.recording = False
        device = Device(1, 2, 1, None)  # RIDEV_REMOVE
        register_raw(C.byref(device), 1, C.sizeof(device))
