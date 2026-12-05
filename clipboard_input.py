"""Temporarily supply Unicode text without taking ownership of the user's data."""
import ctypes as C
from ctypes import wintypes as W
from contextlib import contextmanager
from time import perf_counter, sleep

from src.collector.win32 import api, user


CF_UNICODETEXT = 13
CF_OWNERDISPLAY = 0x80
GMEM_MOVEABLE = 0x02

kernel = C.WinDLL("kernel32", use_last_error=True)
ole = C.WinDLL("ole32", use_last_error=True)
gdi = C.WinDLL("gdi32", use_last_error=True)
allocate = api(kernel, "GlobalAlloc", W.HGLOBAL, W.UINT, C.c_size_t)
lock = api(kernel, "GlobalLock", C.c_void_p, W.HGLOBAL)
unlock = api(kernel, "GlobalUnlock", W.BOOL, W.HGLOBAL)
free = api(kernel, "GlobalFree", W.HGLOBAL, W.HGLOBAL)
duplicate = api(ole, "OleDuplicateData", W.HANDLE, W.HANDLE, W.WORD, W.UINT)
delete_gdi = api(gdi, "DeleteObject", W.BOOL, W.HANDLE)
copy_enhanced = api(gdi, "CopyEnhMetaFileW", W.HANDLE, W.HANDLE, W.LPCWSTR)
delete_enhanced = api(gdi, "DeleteEnhMetaFile", W.BOOL, W.HANDLE)
delete_metafile = api(gdi, "DeleteMetaFile", W.BOOL, W.HANDLE)
open_clipboard = api(user, "OpenClipboard", W.BOOL, W.HWND)
close_clipboard = api(user, "CloseClipboard", W.BOOL)
clipboard_owner = api(user, "GetClipboardOwner", W.HWND)
empty_clipboard = api(user, "EmptyClipboard", W.BOOL)
enum_formats = api(user, "EnumClipboardFormats", W.UINT, W.UINT)
get_data = api(user, "GetClipboardData", W.HANDLE, W.UINT)
set_data = api(user, "SetClipboardData", W.HANDLE, W.UINT, W.HANDLE)
register_format = api(user, "RegisterClipboardFormatW", W.UINT, W.LPCWSTR)
available_format = api(user, "IsClipboardFormatAvailable", W.BOOL, W.UINT)


class MetafilePicture(C.Structure):
    _fields_ = [("mode", W.LONG), ("width", W.LONG), ("height", W.LONG), ("metafile", W.HANDLE)]


def data_kind(format_id):
    # Display formats have the same handle type as their regular counterparts.
    return {0x82: 2, 0x83: 3, 0x8E: 14}.get(format_id, format_id)


def release_data(format_id, handle):
    kind = data_kind(format_id)
    if kind in (2, 9):  # Bitmap or palette.
        delete_gdi(handle)
    elif kind == 14:  # Enhanced metafile.
        delete_enhanced(handle)
    else:
        if kind == 3:  # The picture contains a separate Windows metafile handle.
            pointer = lock(handle)
            if pointer:
                delete_metafile(C.cast(pointer, C.POINTER(MetafilePicture)).contents.metafile)
                unlock(handle)
        free(handle)


@contextmanager
def opened(owner):
    deadline = perf_counter()+1.0
    while not open_clipboard(owner):
        if perf_counter() >= deadline:
            raise OSError("Windows 클립보드 사용 대기 시간 초과")
        sleep(.02)
    try:
        yield
    finally:
        close_clipboard()


def snapshot(backups):
    format_id = 0
    while True:
        C.set_last_error(0)
        format_id = enum_formats(format_id)
        if not format_id:
            if C.get_last_error():
                raise OSError("기존 클립보드 형식 확인 실패")
            return
        if format_id == CF_OWNERDISPLAY or 0x200 <= format_id <= 0x2FF:
            raise OSError("현재 클립보드 형식을 안전하게 보존할 수 없어 검색을 중지했습니다.")
        source = get_data(format_id)
        kind = data_kind(format_id)
        clone = (copy_enhanced(source, None) if kind == 14 else duplicate(source, kind, GMEM_MOVEABLE)) if source else None
        if not clone:
            raise OSError("기존 클립보드 내용 복사 실패 · 무기 검색 중지")
        backups[format_id] = clone


def write_data(format_id, payload):
    handle = allocate(GMEM_MOVEABLE, len(payload))
    if not handle:
        raise OSError("검색어 클립보드 메모리 할당 실패")
    try:
        pointer = lock(handle)
        if not pointer:
            raise OSError("검색어 클립보드 메모리 접근 실패")
        try:
            C.memmove(pointer, payload, len(payload))
        finally:
            unlock(handle)
        if not set_data(format_id, handle):
            raise OSError("검색어 클립보드 쓰기 실패")
    except BaseException:
        free(handle)
        raise


@contextmanager
def temporary_text(value, owner):
    payload = (value+"\0").encode("utf-16-le")
    # The GUI owns the temporary data so its message loop can service clipboard messages.
    marker = register_format("SnowHunting.TemporarySearch")
    if not owner or not marker:
        raise OSError("검색용 클립보드 창을 준비하지 못했습니다.")
    backups = {}
    replaced = False
    installed = False

    def is_current():
        return clipboard_owner() == owner and (not installed or available_format(marker))

    try:
        with opened(owner):
            snapshot(backups)
            if not empty_clipboard():
                raise OSError("검색용 클립보드 준비 실패")
            replaced = True
            # Keep the temporary search away from Windows clipboard history and sync.
            excluded = register_format("ExcludeClipboardContentFromMonitorProcessing")
            if excluded:
                write_data(excluded, b"\0")
            write_data(marker, b"\0")
            installed = True
            write_data(CF_UNICODETEXT, payload)

        def require_current():
            if not is_current():
                raise OSError("붙여넣기 전에 클립보드가 변경되었습니다.")

        yield require_current
    finally:
        try:
            if replaced and is_current():
                with opened(owner):
                    # A copy made while Roblox was processing the paste takes priority.
                    if is_current():
                        if not empty_clipboard():
                            raise OSError("기존 클립보드 복원 준비 실패")
                        for format_id, handle in tuple(backups.items()):
                            if set_data(format_id, handle):
                                del backups[format_id]
                        if backups:
                            raise OSError("일부 클립보드 형식을 복원하지 못했습니다.")
        finally:
            for format_id, handle in backups.items():
                release_data(format_id, handle)
