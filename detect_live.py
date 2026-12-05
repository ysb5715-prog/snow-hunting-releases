"""Live detection preview using the collector's Windows capture backend."""
import threading
import json
import logging
import math
import os
from contextlib import nullcontext
from dataclasses import asdict, replace, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from collections import Counter
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
from queue import Empty, Queue
from time import perf_counter
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

import mss
from mss.exception import ScreenShotError
from PIL import Image, ImageDraw, ImageFont, ImageStat, ImageTk

from src.collector.storage import Archive, Settings
from src.collector.win32 import Window, physical_pixels
from inference import CLASSES, ROOT, Detector
from ground_direction import forward_endpoint, ground
from player_anchor import Anchor
from entry_detection import EntryDetector, EntryStatus
import beta_preferences as beta
from global_shortcut import GlobalShortcut
from popup_detection import PopupDetector
from preview_theme import apply_theme
from termination_alert import deliver, message as termination_message
from tracking import ControlSettings, Hazard, ResultCadence, Scene, TargetPolicy, monster_at, supervise
from tracking_input import WindowsInput
from weapon_scheduler import DEFAULT_COOLDOWN_MS, validate_swap_only_interval
from yaw_calibration import LOG as CALIBRATION_LOG
from runtime_session import RuntimeSession, Phase, SessionInput
from weapon_catalog import catalog, WeaponSetup
from equipment_monitor import EquipmentMonitor
from pitch_calibration import RespawnPitch
from equipment_ui import EquipmentActions, RECOVERY_SHORTCUTS

DEFAULT_CONF = (.40, .40, .35, .25, .25)
CLASS_NAMES = ("소형 몬스터", "대형 몬스터", "특수 몬스터", "마을 포털", "합성방")
USER_DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
CALIBRATION = USER_DATA / "SnowHunting/ground_anchor.json"
CONTROL_CONFIG = CALIBRATION.with_name("tracking.json")
BETA_CONFIG = CALIBRATION.with_name("beta.json")
HAZARD_CONFIDENCE = .15


def hazard_at(kind, box, origin, size, anchor):
    left, _, right, bottom = box
    width, height = size
    if origin is None or bottom >= height - 2:
        return Hazard(kind, None)
    distant = forward_endpoint((origin[0], origin[1] + 4.5), size, anchor.pitch, anchor.fov)
    if bottom + .035 * height < distant[1]:
        return None
    corners = [ground((x, bottom), size, anchor.pitch, anchor.fov) for x in (left, right)]
    if any(point is None for point in corners):
        return Hazard(kind, None)
    (x0, forward), (x1, _) = corners
    side_margin = min(.55, max(.30, (x1 - x0) * .25))
    # Entrances are against the outer wall. Their height is not floor depth.
    depth_margin = .22
    depth = forward - origin[1]
    left_edge = -math.inf if left <= 1 else x0 - origin[0] - side_margin
    right_edge = math.inf if right >= width - 2 else x1 - origin[0] + side_margin
    return Hazard(kind, (left_edge, right_edge, depth - depth_margin, depth + depth_margin))


def view_obstructed(frame):
    # Detect a broad, feature-poor central obstruction. Only camera motion uses this hint.
    gray = frame.resize((96, 64)).convert("L")
    center = gray.crop((26, 15, 70, 44))
    stats = ImageStat.Stat(center)
    middle = stats.stddev[0]
    sides = [ImageStat.Stat(gray.crop(box)).stddev[0]
             for box in ((5, 15, 24, 44), (72, 15, 91, 44))]
    return middle < 13 and (max(sides) > middle + 10 or
                            (middle < 6 and stats.mean[0] < 50))


def read_target_policies(rows, resume):
    targets = tuple(TargetPolicy(**{name: float(row[name]) for name in ("approach", "hold", "loss")})
                    for row in rows)
    if len(targets) != 3 or not all(
            .15 <= p.approach <= 2.5 and 0 <= p.hold <= 6 and .1 <= p.loss <= 4 for p in targets):
        raise ValueError("접근 거리 0.15~2.50, 유지 0~6초, 유실 0.1~4초 범위를 확인하세요.")
    resume = float(resume)
    if not targets[2].approach + .05 <= resume <= 3.:
        raise ValueError("Special 재접근 거리는 접근 거리보다 0.05 이상 커야 하며 최대 3.00입니다.")
    return targets, resume


def read_control(data):
    sensitivity, gain, counts = (float(data[key]) for key in ("sensitivity", "gain", "max_counts"))
    if not (math.isfinite(sensitivity) and abs(sensitivity) <= .8 and
            .1 <= gain <= .8 and 1 <= counts <= 80 and counts.is_integer()):
        raise ValueError("제어 설정 범위를 확인하세요.")
    if "targets" in data:
        targets, resume = read_target_policies(data["targets"], data["special_resume"])
    else:
        near, grace = float(data.get("near", .35)), float(data.get("grace", .65))
        if not (.15 <= near <= 1.5 and .2 <= grace <= 2):
            raise ValueError("이전 제어 설정 범위를 확인하세요.")
        approach = near + .25
        targets = (TargetPolicy(approach, 0., grace), TargetPolicy(approach + .06, .24, grace),
                   TargetPolicy(approach, 1.25, 1.5))
        resume = approach + .18
    interval = data.get("shift_interval", 0)
    if type(interval) is not int or not 0 <= interval <= 2147483647:
        raise ValueError("시프트락 갱신 간격은 0 이상의 정수 초로 입력하세요.")
    try:
        cooldown = validate_swap_only_interval(data.get("weapon_cooldown_ms", DEFAULT_COOLDOWN_MS))
    except ValueError:
        cooldown = DEFAULT_COOLDOWN_MS
    return ControlSettings(sensitivity, gain, int(counts), targets, resume, interval,
                           data.get("anti_idle", True) is not False, cooldown)


def load_control(data):
    settings = read_control(data)
    if "motion_version" not in data and (settings.gain, settings.max_counts) == (.45, 36):
        defaults = ControlSettings()
        settings = replace(settings, gain=defaults.gain, max_counts=defaults.max_counts)
    return settings


def analyze(frame, result, thresholds, anchor):
    feet, status = anchor.locate(frame) if anchor else (None, "미보정")
    origin = ground(feet, frame.size, anchor.pitch, anchor.fov) if feet else None
    if feet and origin is None:
        status = "발밑 지면 투영 불가 · 피치/FOV 확인"
    endpoint = forward_endpoint(origin, frame.size, anchor.pitch, anchor.fov) if origin else None
    labels = []
    counts = Counter()
    monsters = []
    monster_boxes = []
    hazards = []
    for left, top, right, bottom, confidence, class_id in result.boxes.data.cpu().tolist():
        idx = int(class_id)
        hazard = idx >= 3
        if not hazard:
            monster_boxes.append((left, top, right, bottom))
        if hazard and confidence >= min(HAZARD_CONFIDENCE, thresholds[idx]):
            zone = hazard_at(CLASSES[idx], (left, top, right, bottom), origin, frame.size, anchor)
            if zone is not None:
                hazards.append(zone)
        if confidence < thresholds[idx]:
            continue
        counts[idx] += 1
        contact = ((left + right) / 2, bottom)
        monster = None
        label = f"{CLASS_NAMES[idx]} {confidence:.2f}"
        if hazard:
            label += " [진입 주의]"
        else:
            target = ground(contact, frame.size, anchor.pitch, anchor.fov) if origin and bottom < frame.height - 2 else None
            monster = monster_at(idx, confidence, origin, target, contact)
            if monster is not None:
                monsters.append(monster)
                label += f" {monster.angle:+.0f}°"
            elif origin:
                label += " 방향 확인 불가"
        labels.append(((left, top, right, bottom), label, hazard, monster is not None))
    return ((feet, endpoint, labels), counts, status, tuple(monsters), origin is not None,
            tuple(hazards), tuple(monster_boxes), feet)


@lru_cache(maxsize=8)
def preview_font(size):
    try:
        return ImageFont.truetype("malgun.ttf", size)
    except OSError:
        return ImageFont.load_default(size=size)


def draw_preview(frame, overlay):
    preview = frame.copy()
    draw = ImageDraw.Draw(preview)
    font = preview_font(size=max(15, frame.height // 45))
    feet, endpoint, labels = overlay
    if endpoint:
        draw.line([feet, endpoint], fill="cyan", width=4)
        heading = math.atan2(endpoint[1] - feet[1], endpoint[0] - feet[0])
        for wing in (-.5, .5):
            tail = (endpoint[0] - 13 * math.cos(heading + wing), endpoint[1] - 13 * math.sin(heading + wing))
            draw.line([tail, endpoint], fill="cyan", width=4)
        draw.ellipse((feet[0]-6, feet[1]-6, feet[0]+6, feet[1]+6), fill="cyan")
        draw.text((feet[0]+8, feet[1]), "발밑 / 전방", font=font, fill="cyan", stroke_width=2, stroke_fill="black")
    for box, label, hazard, projected in labels:
        left, top, right, y = box
        color = "orange" if hazard else "lime"
        draw.rectangle(box, outline=color, width=3)
        x = (left + right) / 2
        if not hazard:
            draw.ellipse((x-5, y-5, x+5, y+5), fill=color)
        if projected:
            draw.line([feet, (x, y)], fill=color, width=2)
        draw.text((left, max(0, top - font.size)), label, font=font, fill=color, stroke_width=2, stroke_fill="black")
    return preview


class CaptureFeed:
    """One pending image. A failed grab invalidates even an inference already running."""
    def __init__(self, enabled, latest_scene, capture_health=None, runtime=None):
        self.enabled, self.latest_scene = enabled, latest_scene
        self.condition = threading.Condition()
        self.closing = threading.Event()
        self.pending = None
        self.latest_raw = None
        self.geometry = None
        self.capture_health = capture_health
        self.barrier = 0.
        self.runtime = runtime
        self.thread = threading.Thread(target=self.run, name="roblox-capture", daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.closing.set()
        self.thread.join()

    def offer(self, raw):
        geometry = (raw.hwnd, raw.frame.size) if raw.frame is not None else None
        with self.condition, self.runtime.lock if self.runtime is not None else nullcontext():
            if self.runtime is not None and (raw.generation != self.runtime.generation or not self.enabled.is_set()):
                return False
            if self.capture_health is not None:
                self.capture_health[0] = (raw.captured, geometry)
            if geometry is None or geometry != self.geometry:
                self.barrier = raw.captured
                self.latest_scene[0] = raw if geometry is None else replace(raw, frame=None, inference_pending=True)
            self.geometry = geometry
            self.pending = raw
            self.latest_raw = raw
            self.condition.notify()

    def reset(self):
        with self.condition:
            self.pending = self.geometry = None
            self.latest_raw = None
            self.barrier = perf_counter()
            self.latest_scene[0] = None
            if self.capture_health is not None:
                self.capture_health[0] = None
            self.condition.notify_all()

    def take(self, block=True):
        with self.condition:
            if block:
                self.condition.wait_for(lambda: self.pending is not None or self.closing.is_set(), .1)
            raw, self.pending = self.pending, None
            return raw

    def commit(self, scene):
        with self.condition, self.runtime.lock if self.runtime is not None else nullcontext():
            if self.runtime is not None and (scene.generation != self.runtime.generation or not self.enabled.is_set()):
                return False
            if scene.captured < self.barrier or self.geometry is None:
                return False
            self.latest_scene[0] = scene
            return True

    def run(self):
        try:
            physical_pixels()
            target = Window()
            with mss.mss() as screen:
                while not self.closing.is_set():
                    if not self.enabled.wait(.1):
                        continue
                    if self.closing.is_set():
                        break
                    ticket = self.runtime.begin_capture() if self.runtime is not None else None
                    if self.runtime is not None and ticket is None:
                        continue
                    start = perf_counter()
                    frame = None
                    captured = perf_counter()
                    try:
                        status, box = target.probe()
                        # Frame age begins at capture, after checking the target window.
                        captured = perf_counter()
                        if status == "연결됨" and (self.runtime is None or self.runtime.current(ticket)):
                            frame, status = target.capture(screen, box)
                    except (ScreenShotError, OSError):
                        status = "Windows 화면 캡처 실패"
                    finally:
                        if self.runtime is not None:
                            self.runtime.finish_capture()
                    self.offer(Scene(captured, target.hwnd, frame=frame, capture_status=status,
                                     capture_seconds=perf_counter() - captured,
                                     generation=ticket.generation if ticket else 0))
                    period = 1/30 if frame is not None else .1
                    self.closing.wait(max(0., start + period - perf_counter()))
        except Exception as exc:
            self.offer(Scene(perf_counter(), None, capture_status=f"캡처 오류 · {exc}",
                             generation=self.runtime.generation if self.runtime else 0))


def detect(stop, enabled, output, options, latest_scene, armed, popup_pause, entry_status,
           capture_health=None, model_ready=None, runtime=None, feed_holder=None, probe=None):
    import sys
    from detection_pipeline import run
    return run(sys.modules[__name__], stop, enabled, output, options, latest_scene, armed, popup_pause,
               entry_status, capture_health, model_ready, runtime, feed_holder, probe)


class TargetSettingsDialog(simpledialog.Dialog):
    def __init__(self, parent, settings):
        self.settings = settings
        super().__init__(parent, "몬스터 목표 설정")

    def body(self, master):
        self.rows = []
        for col, label in enumerate(("몬스터", "접근 거리", "범위 유지(초)", "유실 유예(초)")):
            ttk.Label(master, text=label).grid(row=0, column=col, padx=5, pady=4)
        for row, (name, policy) in enumerate(zip(("Small", "Large", "Special"), self.settings.targets), 1):
            ttk.Label(master, text=name).grid(row=row, column=0, sticky="w")
            self.rows.append({field: self.entry(master, row, col, getattr(policy, field))
                              for col, field in enumerate(("approach", "hold", "loss"), 1)})
        ttk.Label(master, text="Special 재접근 거리").grid(row=4, column=0, sticky="w", pady=6)
        self.resume = self.entry(master, 4, 1, self.settings.special_resume)
        ttk.Label(master, text="거리는 카메라 높이를 기준으로 추정합니다.").grid(
            row=5, column=0, columnspan=4, sticky="w")
        return self.rows[0]["approach"]

    @staticmethod
    def entry(master, row, col, value):
        field = ttk.Entry(master, width=9)
        field.insert(0, f"{value:g}")
        field.grid(row=row, column=col, padx=5, pady=3)
        return field

    def validate(self):
        try:
            rows = [{name: field.get() for name, field in row.items()} for row in self.rows]
            self.result = read_target_policies(rows, self.resume.get())
        except ValueError as exc:
            messagebox.showerror("몬스터 목표 설정", str(exc), parent=self)
            return False
        return True


from preview_actions import LifecycleActions
from hunting_ui import HuntingLayout
from app_identity import apply_icon, prepare_process


class Preview(EquipmentActions, LifecycleActions):
    class_names = CLASS_NAMES
    default_conf = DEFAULT_CONF
    read_control = staticmethod(read_control)
    read_target_policies = staticmethod(read_target_policies)
    draw_preview = staticmethod(draw_preview)
    beta_path = BETA_CONFIG
    control_path = CONTROL_CONFIG
    hotkey_choices = beta.HOTKEY_CHOICES

    def __init__(self, root):
        self.root = root
        self.stop = threading.Event()
        self.enabled = threading.Event()
        self.output = Queue(maxsize=1)
        self.saved = Queue()
        self.latest_scene = [None]
        self.capture_health = [None]
        self.frame_metrics = [(None, None, None)]
        self.armed = threading.Event()
        self.popup_pause = threading.Event()
        self.entry_status = [EntryStatus()]
        self.preferences, self.preference_warning = beta.load(BETA_CONFIG)
        apply_theme(root, self.preferences.theme)
        self.hotkey_registered = False
        self.bound_hotkey = None
        self._shortcut_capture = None
        self.notified_session = None
        self.endings = Queue()
        self.alert_results = Queue()
        alert_log = logging.getLogger("snow-alert")
        if not alert_log.handlers:
            from logging.handlers import RotatingFileHandler
            CALIBRATION.parent.mkdir(parents=True, exist_ok=True)
            alert_handler = RotatingFileHandler(CALIBRATION.with_name("alerts.log"), maxBytes=262144,
                                               backupCount=1, encoding="utf-8")
            alert_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
            alert_log.addHandler(alert_handler)
            alert_log.setLevel(logging.INFO)
        self.control_commands, self.control_reports = Queue(), Queue()
        self.control_session = 0
        self.toggle_request = threading.Event()
        self.control = ControlSettings()
        data = {}
        attack_enabled = False
        try:
            data = json.loads(CONTROL_CONFIG.read_text(encoding="utf-8"))
            self.control = load_control(data)
            attack_enabled = data.get("weapon_swap") is True
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            pass
        self.weapon_catalog = catalog()
        try:
            self.weapon_setup = WeaponSetup.load(data.get("weapons"), {weapon.identifier for weapon in self.weapon_catalog})
        except (ValueError, TypeError, AttributeError):
            self.weapon_setup = WeaponSetup()
        self.options = [(DEFAULT_CONF, 960, None)]
        self.model_ready = threading.Event()
        self.click_mode = None
        self.manual_reference = None
        self.anchor = self.respawn_pitch = self.pitch_recording = None
        self._save_pitch_recording = False
        try:
            data = json.loads(CALIBRATION.read_text(encoding="utf-8"))
            if data:
                saved_pitch = data.pop("respawn_pitch", None)
                if saved_pitch:
                    try:
                        self.respawn_pitch = RespawnPitch.load(saved_pitch)
                    except (TypeError, ValueError):
                        pass
                data.pop("template", None)
                if data:
                    self.anchor = Anchor(**data)
        except (OSError, ValueError, TypeError, KeyError):
            pass
        self.frame = None
        self.saving = False
        self.runtime = RuntimeSession(self.enabled)
        self.feed_holder = [None]
        inputs = WindowsInput()
        inputs.clipboard_hwnd = root.winfo_id()
        self.equipment = EquipmentMonitor(self.weapon_catalog,
            lambda: self.feed_holder[0].latest_raw if self.feed_holder[0] else None,
            self.runtime, self.weapon_setup, CALIBRATION.with_name("equipment.log"), inputs,
            lambda frame: self.popup_pause.is_set() or self.entry_status[0].visible or view_obstructed(frame),
            lambda: self.respawn_pitch)
        self.probe = (threading.Event(), threading.Event(), [])
        self._closing = False
        self._after_stop = self._redraw_id = self._alert_save_id = None
        self._start_deadline = self._calibration_wait = None
        self._control_dispatched = False
        self.page, self.display = "dashboard", None
        self.size = tk.StringVar(value="960")
        self.weapon_swap = tk.BooleanVar(value=attack_enabled)
        self.overlay_enabled = tk.BooleanVar(value=True)
        self.equipment_text = tk.StringVar(value="무기 감지 대기 · 무기 스왑 메뉴에서 사용 무기를 선택하세요.")
        self.weapon_interval_label = tk.StringVar()
        self.idle_options, self.idle_status = [self.control.anti_idle], [None]
        self.idle_enabled = tk.BooleanVar(value=self.control.anti_idle)
        self.theme_field = tk.StringVar(value=self.preferences.theme)
        for name, value in {
            "status": "모델 준비 중 · 대기 상태에서는 화면을 캡처하지 않습니다.",
            "hardware": "GPU 확인 중", "save_status": "", "phase_text": "대기",
            "target_text": "현재 목표 —", "setup_text": "", "features_text": "",
            "hotkey_text": "", "preview_state": "정지 · 마지막 화면",
            "fps_text": "—", "inference_text": "—", "latency_text": "—", "capture_text": "—",
            "shortcut_status": "", "shortcut_last": "마지막 단축키 수신 없음",
            "control_status": "자동 입력 꺼짐", "control_timing": "", "idle_text": ""
        }.items():
            setattr(self, name, tk.StringVar(value=value))
        apply_icon(root)
        self.shortcut = GlobalShortcut(secondary_bindings=tuple((name, *beta.hotkey_binding(name)) for name in RECOVERY_SHORTCUTS))
        self.layout = HuntingLayout(self)
        for variable in (self.alerts_field, self.webhook_field, self.mention_field):
            variable.trace_add("write", self.schedule_alert_save)
        self.bind_shortcut(self.preferences.hotkey)
        self.update_weapon_interval_label()
        if self.preference_warning:
            self.save_status.set(self.preference_warning)
        self.configure()
        self.refresh_summary()
        self.feed_holder[0] = CaptureFeed(self.enabled, self.latest_scene, self.capture_health, self.runtime)
        self.feed_holder[0].__enter__()
        self.thread = threading.Thread(target=detect, args=(
            self.stop, self.enabled, self.output, self.options, self.latest_scene, self.armed,
            self.popup_pause, self.entry_status, self.capture_health, self.model_ready, self.runtime, self.feed_holder, self.probe), daemon=True)
        self.control_thread = threading.Thread(target=supervise, args=(
            self.stop, self.control_commands, self.latest_scene, self.control_reports, SessionInput(inputs, self.runtime),
            self.popup_pause, self.entry_status, self.toggle_request, self.frame_metrics,
            CALIBRATION.with_name("input_trace.log"), self.capture_health, self.endings,
            self.idle_options, self.idle_status, self.runtime))
        self.control_thread.start()
        self.thread.start()
        self.equipment.thread.start()
        root.bind("<Escape>", lambda _: self.stop_tracking("취소 · 사용자 중지"))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.poll_id = root.after(50, self.poll)

    def configure(self, *_):
        if self.armed.is_set():
            self.stop_tracking("탐지 설정 변경 · 자동 제어 종료")
        try:
            values = tuple(float(field.get()) for field in self.conf)
            if not all(math.isfinite(value) and .01 <= value <= 1 for value in values):
                raise ValueError
        except ValueError:
            self.save_status.set("Confidence는 0.01~1.00 사이 숫자를 입력하세요.")
            return
        self.options[0] = (values, int(self.size.get()), self.anchor)

    def update_weapon_interval_label(self):
        count = len(self.weapon_setup.attack_slots)
        interval = self.control.weapon_cooldown_ms / count
        self.weapon_interval_label.set(f"총 {count}개 · 전환 간격 {interval:.4f}ms")

    def change_idle_setting(self):
        self.idle_options[0] = self.idle_enabled.get()
        self.control = replace(self.control, anti_idle=self.idle_options[0])
        self.save_control()

    def control_settings(self):
        self.stop_tracking("제어 설정 편집")
        c = self.control
        value = simpledialog.askstring(
            "추적 제어 설정",
            "회전 강도(0.1~0.8), 18Hz 환산 마우스 이동 상한(1~80)을 쉼표로 구분해 입력하세요.",
            initialvalue=f"{c.gain}, {c.max_counts}", parent=self.root)
        if value is None:
            return
        try:
            gain, max_counts = value.split(",")
            self.control = read_control({**asdict(c), "gain": gain, "max_counts": max_counts})
        except ValueError as exc:
            messagebox.showerror("제어 설정", f"입력값을 확인하세요. {exc}", parent=self.root)
            return
        self.save_control()

    def shift_settings(self):
        self.stop_tracking("시프트락 갱신 설정 편집")
        interval = simpledialog.askinteger(
            "시프트락 갱신 간격", "사냥 중 왼쪽 Shift를 두 번 누르는 간격(초)\n0 = 끄기",
            initialvalue=self.control.shift_interval, minvalue=0, maxvalue=2147483647, parent=self.root)
        if interval is not None:
            self.control = replace(self.control, shift_interval=interval)
            self.save_control()

    def target_settings(self):
        self.stop_tracking("목표 설정 편집")
        result = TargetSettingsDialog(self.root, self.control).result
        if result is not None:
            policies, resume = result
            self.control = replace(self.control, targets=policies, special_resume=resume)
            self.save_control()

    def bind_shortcut(self, name):
        modifiers, vk = beta.hotkey_binding(name)
        try:
            error = self.shortcut.bind(name, modifiers, vk)
        except TimeoutError:
            error = "입력 스레드 응답 없음"
        if error:
            previous = f" · {self.bound_hotkey} 유지" if self.hotkey_registered else ""
            self.shortcut_status.set(f"{name} 등록 실패 ({error}){previous}")
            return False
        self.hotkey_registered = True
        self.shortcut_status.set(f"{name} 등록됨 · 시작·중지")
        self.bound_hotkey = name
        self.runtime.emergency_enabled = name.split("+")[-1] != "F10"
        self.refresh_summary()
        return True

    def preferences_dialog(self):
        if self.armed.is_set():
            self.control_status.set("자동 사냥을 중지한 뒤 설정하세요.")
            return
        window = tk.Toplevel(self.root)
        window.title("단축키·Discord 알림·테마")
        window.transient(self.root)
        window.grab_set()
        panel = ttk.Frame(window, padding=12)
        panel.pack(fill="both", expand=True)
        name = tk.StringVar(value=self.preferences.hotkey)
        alerts = tk.BooleanVar(value=self.preferences.alerts)
        dark = tk.BooleanVar(value=self.preferences.theme == "dark")
        ttk.Label(panel, text="시작·중지 단축키").grid(row=0, column=0, sticky="w")
        choice = ttk.Combobox(panel, textvariable=name, values=[*beta.HOTKEYS, "직접 입력"],
                             state="readonly", width=22, height=14)
        choice.grid(row=0, column=1, sticky="w")

        def custom(_):
            if name.get() != "직접 입력":
                return
            value = simpledialog.askstring("단축키 직접 입력", "예: F8, Z, [, Ctrl+F8", parent=window)
            name.set(value.strip() if value else self.preferences.hotkey)

        choice.bind("<<ComboboxSelected>>", custom)
        ttk.Checkbutton(panel, text="자동 사냥 비정상 종료 시 Discord 알림",
                        variable=alerts).grid(row=1, columnspan=2, sticky="w", pady=8)
        fields = []
        for row, (label, value) in enumerate((("웹후크 URL", self.preferences.webhook),
                                             ("멘션할 사용자 ID (선택)", self.preferences.user_id)), 2):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w")
            field = ttk.Entry(panel, width=48, show="*" if row == 2 else "")
            field.insert(0, value)
            field.grid(row=row, column=1, pady=4)
            fields.append(field)

        def apply():
            old = self.preferences
            try:
                updated = beta.Preferences(name.get(), alerts.get(), fields[0].get().strip(),
                                           fields[1].get().strip(), "dark" if dark.get() else "light").validate()
                if not self.bind_shortcut(updated.hotkey):
                    return
                try:
                    beta.save(BETA_CONFIG, updated)
                except Exception:
                    self.bind_shortcut(old.hotkey)
                    raise
                self.preferences = updated
            except (OSError, ValueError) as exc:
                messagebox.showerror("설정 저장 실패", str(exc), parent=window)
                return
            window.destroy()
            apply_theme(self.root, updated.theme)

        ttk.Checkbutton(panel, text="다크 모드", variable=dark).grid(row=4, columnspan=2, sticky="w")
        ttk.Button(panel, text="저장", command=apply).grid(row=5, columnspan=2, pady=10)
        test_status = tk.StringVar()
        ttk.Label(panel, textvariable=test_status).grid(row=7, columnspan=2, sticky="w")
        def test():
            try:
                settings = beta.Preferences(name.get(), alerts.get(), fields[0].get().strip(),
                                            fields[1].get().strip(), "dark" if dark.get() else "light").validate()
                if not settings.webhook:
                    raise ValueError("웹후크 URL을 입력하세요.")
                beta.save(BETA_CONFIG, settings)
                self.preferences = replace(self.preferences, alerts=settings.alerts,
                                           webhook=settings.webhook, user_id=settings.user_id)
            except (OSError, ValueError) as exc:
                test_status.set(str(exc))
                return
            test_status.set("테스트 메시지 전송 중")
            results = Queue()
            deliver(settings, "설원 자동 사냥 · Discord 연결 테스트 메시지입니다.", results, test=True)
            def poll_result():
                if not window.winfo_exists():
                    return
                try:
                    test_status.set(results.get_nowait())
                except Empty:
                    window.after(100, poll_result)
            window.after(100, poll_result)
        ttk.Button(panel, text="테스트 메시지 보내기", command=test).grid(row=6, columnspan=2)
        pending = [None]
        def autosave():
            if pending[0]:
                window.after_cancel(pending[0])
            def persist():
                pending[0] = None
                try:
                    updated = replace(self.preferences, alerts=alerts.get(), webhook=fields[0].get().strip(),
                                      user_id=fields[1].get().strip()).validate()
                    beta.save(BETA_CONFIG, updated)
                    self.preferences = updated
                    test_status.set("알림 설정 저장됨")
                except (OSError, ValueError):
                    test_status.set("알림 설정 입력을 확인하고 저장하세요.")
            pending[0] = window.after(500, persist)
        for field in fields:
            field.bind("<KeyRelease>", lambda _: autosave())
        alerts.trace_add("write", lambda *_: autosave())





    def manual_sensitivity(self):
        if self.armed.is_set():
            self.control_status.set("자동 제어를 중지한 뒤 감도를 입력하세요.")
            return
        value = simpledialog.askstring(
            "마우스 감도 직접 입력",
            "마우스 ΔX 1단위당 회전 각도(°)를 입력하세요.\n"
            "양의 ΔX에서 오른쪽으로 돌면 양수, 왼쪽으로 돌면 음수입니다.\n"
            "절댓값 범위는 0.01~0.80입니다.",
            initialvalue=f"{self.control.sensitivity:.4f}" if self.control.sensitivity else "",
            parent=self.root)
        if value is None:
            return
        try:
            sensitivity = float(value)
            if not .01 <= abs(sensitivity) <= .8:
                raise ValueError
        except ValueError:
            messagebox.showerror("마우스 감도", "절댓값 0.01~0.80 사이의 숫자를 입력하세요.", parent=self.root)
            return
        self.save_sensitivity(sensitivity)
        self.control_status.set(f"수동 입력 감도 · {sensitivity:+.4f}°/count")
        CALIBRATION_LOG.info("수동 감도 입력 %+.4f°/count", sensitivity)

    def save_sensitivity(self, sensitivity):
        self.control = replace(self.control, sensitivity=sensitivity)
        self.save_control()

    def save_control(self):
        saved = self.write_config(CONTROL_CONFIG, {**asdict(self.control), "motion_version": 2,
                                                  "weapon_swap": self.weapon_swap.get(), "weapons": self.weapon_setup.as_dict()})
        self.refresh_summary()
        return saved


    def store_anchor(self, anchor):
        if self.armed.is_set():
            self.stop_tracking("발밑 설정 변경 · 자동 제어 종료")
        self.anchor = anchor
        values, size, _ = self.options[0]
        self.options[0] = (values, size, anchor)
        self.write_config(CALIBRATION, self.calibration_data(self.respawn_pitch))

    def calibration_data(self, respawn_pitch):
        settings = dict(vars(self.anchor)) if self.anchor else {}
        if respawn_pitch:
            settings["respawn_pitch"] = asdict(respawn_pitch)
        return settings or None

    def save_respawn_pitch(self, calibration):
        if not self.write_config(CALIBRATION, self.calibration_data(calibration)):
            self.status.set("부활 피치 저장 실패 · 설정 파일을 확인하세요.")
            return False
        self.respawn_pitch = calibration
        return True

    def write_config(self, path, data):
        temporary = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                    suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(data, stream)
            temporary.replace(path)
            return True
        except OSError as exc:
            self.save_status.set(f"보정 저장 실패 · {exc}")
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            return False







    def save(self):
        if self.frame is None or self.saving:
            return
        frame = self.frame.copy()
        self.saving = True
        self.save_button.state(["disabled"])

        def write():
            try:
                path = Archive().store(frame, Settings(str(ROOT / "review_frames")), manual=True)
                self.saved.put(f"원본 저장 · {path}")
            except Exception as exc:
                self.saved.put(f"저장 실패 · {exc}")

        threading.Thread(target=write, daemon=True).start()




if __name__ == "__main__":
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s [감도 보정] %(message)s", datefmt="%H:%M:%S"))
    CALIBRATION_LOG.addHandler(handler)
    CALIBRATION_LOG.setLevel(logging.INFO)
    physical_pixels()
    prepare_process()
    app = tk.Tk()
    Preview(app)
    app.mainloop()
