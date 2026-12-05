"""User-selected shortcut and optional Discord entry alerts."""
import base64
import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.request import Request, HTTPRedirectHandler, build_opener

from src.collector.win32 import api

HOTKEYS = {f"F{number}": 0x6F + number for number in range(1, 13)}
HOTKEYS.update({key: ord(key) for key in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"})
HOTKEYS.update(dict(zip(("[", "]", ";", "'", ",", ".", "/", "\\", "-", "=", "`"),
                        (0xDB, 0xDD, 0xBA, 0xDE, 0xBC, 0xBE, 0xBF, 0xDC, 0xBD, 0xBB, 0xC0))))
HOTKEYS.update({"Space": 0x20, "Insert": 0x2D, "Home": 0x24, "End": 0x23,
                "PageUp": 0x21, "PageDown": 0x22, "Delete": 0x2E, "Pause": 0x13,
                "마우스 4": 0x05, "마우스 5": 0x06})
HOTKEY_CHOICES = tuple(f"F{number}" for number in range(1, 13)) + (
    "PageUp", "PageDown", "Home", "End", "Insert", "Delete", "Pause", "Space", "직접 입력")
KEY_NAMES = {vk: name for name, vk in HOTKEYS.items()}
MODIFIERS = {"Ctrl": 2, "Alt": 1, "Shift": 4}


def shortcut_name(modifiers, vk):
    if vk in KEY_NAMES:
        return "+".join([name for name, mask in MODIFIERS.items() if modifiers & mask] + [KEY_NAMES[vk]])


def hotkey_binding(name):
    parts = name.split("+")
    modifiers = 0x4000
    for modifier in parts[:-1]:
        if modifier not in MODIFIERS:
            raise ValueError("Ctrl, Alt, Shift와 키 이름을 사용하세요.")
        modifiers |= MODIFIERS[modifier]
    key = parts[-1]
    if key not in HOTKEYS:
        raise ValueError("목록의 키 또는 Ctrl+F8 같은 조합을 입력하세요.")
    return modifiers, HOTKEYS[key]
WEBHOOK = re.compile(r"https://(?:canary\.|ptb\.)?discord(?:app)?\.com/api(?:/v\d+)?/webhooks/\d+/[\w.-]+")


class Blob(C.Structure):
    _fields_ = [("size", W.DWORD), ("data", C.POINTER(C.c_ubyte))]


def protect(value, decrypt=False):
    crypt = C.WinDLL("crypt32", use_last_error=True)
    kernel = C.WinDLL("kernel32", use_last_error=True)
    name = "CryptUnprotectData" if decrypt else "CryptProtectData"
    call = api(crypt, name, W.BOOL, C.POINTER(Blob), C.c_void_p, C.c_void_p,
               C.c_void_p, C.c_void_p, W.DWORD, C.POINTER(Blob))
    raw = base64.b64decode(value, validate=True) if decrypt else value.encode("utf-8")
    buffer = (C.c_ubyte * len(raw)).from_buffer_copy(raw)
    source, result = Blob(len(raw), buffer), Blob()
    if not call(C.byref(source), None, None, None, None, 1, C.byref(result)):
        raise OSError("Windows 사용자 암호화 저장소 접근 실패")
    try:
        output = C.string_at(result.data, result.size)
        return output.decode("utf-8") if decrypt else base64.b64encode(output).decode("ascii")
    finally:
        api(kernel, "LocalFree", C.c_void_p, C.c_void_p)(result.data)


@dataclass(frozen=True)
class Preferences:
    hotkey: str = "F8"
    alerts: bool = False
    webhook: str = ""
    user_id: str = ""
    theme: str = "light"

    def validate(self):
        if self.theme not in ("light", "dark"):
            raise ValueError("테마 설정을 확인하세요.")
        hotkey_binding(self.hotkey)
        if self.webhook and not WEBHOOK.fullmatch(self.webhook):
            raise ValueError("Discord에서 복사한 웹후크 URL을 확인하세요.")
        if self.user_id and not re.fullmatch(r"\d{15,22}", self.user_id):
            raise ValueError("Discord 사용자 ID는 숫자 15~22자리입니다.")
        if self.alerts and not self.webhook:
            raise ValueError("알림을 켜려면 웹후크 URL을 입력하세요.")
        return self


def load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        secret = data.get("webhook_secret", "")
        webhook = protect(secret, decrypt=True) if secret else ""
        return Preferences(data.get("hotkey", "F8"), data.get("alerts") is True,
                           webhook, data.get("user_id", ""), data.get("theme", "light")).validate(), ""
    except FileNotFoundError:
        return Preferences(), ""
    except (OSError, ValueError, TypeError, AttributeError):
        return Preferences(), "단축키·알림 설정 복원 실패 · 배포 설정에서 확인하세요."


def save(path, settings):
    settings.validate()
    secret = protect(settings.webhook) if settings.webhook else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(dict(hotkey=settings.hotkey, alerts=settings.alerts,
                           webhook_secret=secret, user_id=settings.user_id, theme=settings.theme), stream)
        os.replace(temporary, path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def notify(settings, reason):
    settings.validate()
    if not settings.webhook:
        raise ValueError("웹후크 URL을 입력하세요.")
    mention = f"<@{settings.user_id}> " if settings.user_id else ""
    payload = {"content": mention + reason,
               "allowed_mentions": {"parse": [], "users": [settings.user_id] if settings.user_id else []}}
    request = Request(settings.webhook + "?wait=true",
                      data=json.dumps(payload).encode("utf-8"),
                      headers={"Content-Type": "application/json", "User-Agent": "SnowHuntingBeta/1.0"})
    with build_opener(NoRedirect()).open(request, timeout=12) as response:
        reply = json.load(response)
        if not reply.get("id"):
            raise ValueError("전송 확인 응답 없음")
