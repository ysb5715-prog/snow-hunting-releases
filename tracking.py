"""Closed-loop target following and independent input watchdog."""
from dataclasses import dataclass, replace
from concurrent.futures import ThreadPoolExecutor
import math
from collections import deque
from statistics import median
from queue import Empty
from time import perf_counter, sleep
from datetime import datetime

from ground_direction import direction
from weapon_scheduler import DEFAULT_COOLDOWN_MS
from yaw_calibration import LOG, measure_sensitivity
from yaw_control import CONTROL_PERIOD, YawControl

CALIBRATION_MAX_AGE = 2.5
CALIBRATION_FRAME_GRACE = 3.0
YAW_MAX_AGE = .15
MAX_CONTROL_AGE = .22
IDLE_JUMP_SECONDS = 9 * 60
YAW_REVERSAL_CONFIRM = 12.
MAX_YAW_FROM_FRAME = 22.
MOVE_LEASE = .16
MOVE_KEYS = {0: "W", 45: "WD", 90: "D", 135: "SD", 180: "S",
             -135: "AS", -90: "A", -45: "WA"}
KEY_HEADINGS = {frozenset(keys): heading for heading, keys in MOVE_KEYS.items()}
KEEP_SECTOR_DEGREES = 30
WALK_WITHOUT_PROGRESS = .60
YAW_WITHOUT_PROGRESS = 40.
DISTANCE_PROGRESS = .10
ANGLE_PROGRESS = 8.
HAZARD_RECHECK = .35
SPECIAL = 2
RANGE_MARGIN = .10
CAL_COUNTS = 32
CAL_SAMPLES = 5


@dataclass(frozen=True)
class Monster:
    kind: int
    confidence: float
    angle: float
    distance: float
    point: tuple


@dataclass(frozen=True)
class Hazard:
    kind: str
    # Left, right, near and far in ground coordinates relative to the player.
    bounds: tuple | None

    def crosses(self, angle, distance):
        if self.bounds is None:
            return True
        heading = math.radians(angle)
        near, far = 0., distance
        left, right, start, end = self.bounds
        for low, high, component in ((left, right, math.sin(heading)),
                                     (start, end, math.cos(heading))):
            if abs(component) < 1e-6:
                if not low <= 0 <= high:
                    return False
                continue
            entry, exit = sorted((low / component, high / component))
            near, far = max(near, entry), min(far, exit)
            if near > far:
                return False
        return True


@dataclass(frozen=True)
class Scene:
    captured: float
    hwnd: int
    monsters: tuple = ()
    anchor_valid: bool = False
    hazards: tuple = ()
    frame: object = None
    optics: tuple = ()
    hazards_checked: bool = False
    monster_boxes: tuple = ()
    feet: tuple | None = None
    view_obstructed: bool = False
    capture_status: str = ""
    processing_time: float | None = None
    publish_interval: float | None = None
    control_age: float = YAW_MAX_AGE
    inference_pending: bool = False
    capture_seconds: float = 0.
    popup: object = None
    generation: int = 0


class ResultCadence:
    """Bound an already accepted observation's remaining lifetime at publication."""
    def __init__(self):
        self.intervals = deque(maxlen=9)

    def deadline_age(self, processing, interval):
        if processing >= YAW_MAX_AGE or interval is None or not 0 < interval <= YAW_MAX_AGE:
            self.intervals.clear()
            return YAW_MAX_AGE
        self.intervals.append(interval)
        if len(self.intervals) < 3:
            return YAW_MAX_AGE
        typical = median(self.intervals)
        jitter = median(abs(i - typical) for i in self.intervals)
        wait = min(.120, typical + max(.018, 3 * jitter))
        return min(MAX_CONTROL_AGE, max(YAW_MAX_AGE, processing + wait))


def frame_problem(scene, hwnd, focused_at, now, max_age):
    if scene is None:
        return "캡처 없음 · 새 화면이 전달되지 않음"
    if not scene.hwnd or scene.hwnd != hwnd:
        return "Roblox 창을 못 잡음 · 게임 창을 다시 확인하세요."
    if scene.captured < focused_at:
        return "프레임 지연 · Roblox 포커스 이후 새 화면을 받지 못함"
    if scene.inference_pending:
        return "추론 대기 · 캡처 성공 후 안전 검사된 결과 대기"
    if scene.frame is None:
        return f"캡처 없음 · {scene.capture_status or '게임 화면 캡처 실패'}"
    age = now - scene.captured
    if age >= max_age:
        return f"프레임 지연 · 최근 화면 {age * 1000:.0f}ms 경과 (제한 {max_age * 1000:.0f}ms)"
    return None


@dataclass(frozen=True)
class TargetPolicy:
    approach: float
    hold: float
    loss: float


DEFAULT_POLICIES = (TargetPolicy(.60, 0., .65), TargetPolicy(.66, .24, .65),
                    TargetPolicy(.60, 1.25, 1.5))


@dataclass(frozen=True)
class ControlSettings:
    sensitivity: float = 0
    gain: float = .72
    max_counts: int = 72
    targets: tuple = DEFAULT_POLICIES
    special_resume: float = .78
    shift_interval: int = 0
    anti_idle: bool = True
    weapon_cooldown_ms: float = DEFAULT_COOLDOWN_MS


def monster_at(kind, confidence, origin, target, point):
    if target is None:
        return None
    angle = direction(origin, target)
    distance = math.dist(origin, target)
    return Monster(kind, confidence, angle if angle is not None else 0., distance, point)


def wrap(angle):
    return (angle + 180) % 360 - 180


def movement_options(angle, held_heading):
    headings = sorted(MOVE_KEYS, key=lambda heading: abs(wrap(angle - heading)))
    if held_heading is not None and abs(wrap(angle - held_heading)) <= KEEP_SECTOR_DEGREES:
        headings.remove(held_heading)
        headings.insert(0, held_heading)
    return [heading for heading in headings if abs(wrap(angle - heading)) <= 45]


class Tracker:
    def __init__(self, io, submit=None):
        self.io = io
        self.hardware_ready = False
        self.held = set()
        self.report = ("자동 입력 꺼짐", None, 0, None, 0., None)
        self.mode = None
        self.submit = submit
        self.cal_future = None
        self.yaw = YawControl()
        self.frame_gap_started = None
        self.frame_gap_kind = None
        self.input_ready = False
        self.popup_name = None
        self.popup_down = False
        self.popup_available = True
        self.shift_down = False
        self.shift_taps = 0
        self.weapon_idle = True
        self.recovery_attempts = 0

    def start(self, hwnd, settings, now, mode, *, resumed=False):
        self.stop("새 세션")
        if not self.hardware_ready or not hwnd or self.held:
            self.stop("시작·중지 단축키 또는 Roblox 창을 확인하세요.")
            return
        self.hwnd, self.settings, self.mode = hwnd, settings, mode
        self.born = now
        self.await_focus = True
        self.focused_at = None
        self.frame_size = None
        self.frame_gap_started = None
        self.frame_gap_kind = None
        self.input_ready = False
        self.last = now
        self.next_capture = now
        self.yaw = YawControl()
        self.frame_yaw = 0.
        self.tracking_command = False
        self.motion_permitted = False
        self.clear_target()
        self.hazard_guard_until = 0.
        self.recent = []
        self.scan_origin = 0.
        self.relocate_left = .35
        self.relocate_at = None
        self.scan_direction = 1
        self.scanning = False
        self.waiting_for_respawn_target = resumed
        self.respawn_candidate = None
        self.recover_until = 0.
        self.obstructed_frames = 0
        self.last_turn = (0., 0.)
        self.cursor_reference = None
        self.cursor_stable = 0
        self.cursor_first_check = None
        self.cursor_due = now
        self.shift_due = None
        self.shift_after = 0.
        self.popup_gap = None
        self.state_paused_at = None
        self.drift_since = None
        self.pending_reversal = 0
        self.seen = now
        self.cal_step = 0
        self.cal_frames = []
        self.output("Roblox에 6초 안에 포커스를 주세요.")

    def clear_target(self):
        self.target = None
        self.target_frame_yaw = 0.
        self.yaw_total = self.walk_total = 0.
        self.best_angle = self.best_distance = math.inf
        self.target_started = 0.
        self.in_range = False
        self.range_at = None
        self.range_time = 0.
        self.blocked_since = None
        self.yaw.cancel()

    def remember(self, target, expiry, frame_yaw=None):
        bearing = target.angle + (self.frame_yaw if frame_yaw is None else frame_yaw)
        self.recent.append((replace(target, angle=wrap(bearing)), expiry))

    def release(self, keep=()):
        failure = None
        for key in sorted(self.held.difference(keep)):
            try:
                self.io.key(self.hwnd, key, False)
                self.held.remove(key)
                if key == "W":
                    self.relocate_at = None
            except OSError as exc:
                failure = exc
        if failure is not None:
            raise failure

    @property
    def movement_heading(self):
        return KEY_HEADINGS.get(frozenset(self.held))

    @property
    def speed_bound(self):
        # A two-axis game input may add its components rather than normalize them.
        return math.sqrt(2.) if len(self.held) == 2 else 1.

    def stop(self, reason):
        if self.mode == "calibrate":
            LOG.info("%s", reason)
            if self.cal_future:
                self.cal_future.cancel()
                self.cal_future = None
            self.cal_frames = []
            self.cal_baseline = self.cal_outward = ()
        self.mode = None
        if self.shift_taps == 1:
            reason += " · Shift 갱신 중단, 시프트락 상태 확인"
        self.release_shift()
        self.shift_taps = 0
        self.recovery_attempts = 0
        self.release_popup()
        self.popup_name = None
        self.input_ready = False
        self.tracking_command = False
        self.yaw.cancel()
        self.release()
        self.output(reason)

    def output(self, reason, target=None, yaw=0, lost=0., sensitivity=None):
        keys = MOVE_KEYS.get(self.movement_heading, "")
        self.report = (reason, target, yaw, "+".join(keys), lost, sensitivity)

    def choose(self, monsters, hazards, now=None):
        candidates = [m for m in monsters if m.distance <= 4]
        if self.target is None:
            heading = (self.movement_heading or 0.) + self.yaw.position - self.frame_yaw
            candidates = [m for m in candidates if not any(
                hazard.bounds is not None and
                hazard.crosses(m.angle, max(0., m.distance - self.stop_distance(m)))
                for hazard in hazards)]
            candidates = [m for m in candidates if not any(
                m.kind == recent.kind and abs(wrap(m.angle + self.frame_yaw - recent.angle)) <= 12 and
                abs(m.distance - recent.distance) <= .45 for recent, _ in self.recent)]
            return min(candidates, key=lambda m: (
                m.distance + abs(wrap(m.angle - heading)) / 120 - .16 * m.confidence
            ), default=None)
        previous = self.target
        expected = wrap(previous.angle - (self.frame_yaw - self.target_frame_yaw))
        gap = max(0., (now if now is not None else self.seen) - self.seen)
        angle_gate = 22 + min(8., gap * 6.) if previous.kind == SPECIAL else 18
        distance_gate = .60 + min(.25, gap * .20) if previous.kind == SPECIAL else .45

        def cost(m):
            angular = abs(wrap(m.angle - expected)) / angle_gate
            radial = abs(m.distance - previous.distance) / distance_gate
            return math.hypot(angular, radial) if previous.kind == SPECIAL else angular + radial

        same = [m for m in monsters if m.kind == previous.kind and cost(m) <= 1.25]
        same.sort(key=cost)
        if len(same) > 1 and cost(same[1]) - cost(same[0]) < .30:
            return None
        return same[0] if same else None

    def stop_distance(self, target):
        policy = self.settings.targets[target.kind]
        if target.kind == SPECIAL or policy.hold == 0:
            return policy.approach
        return policy.approach * .72

    def path_hazard(self, hazards, target, heading, yaw=0.):
        if not hazards:
            return None
        # Check headings across the rotation while the game applies mouse input.
        steps = max(1, math.ceil(abs(yaw) / 4.))
        for step in range(steps + 1):
            actual = heading + yaw * step / steps
            relative = math.radians(target.angle - actual)
            along = target.distance * math.cos(relative)
            lateral = target.distance * math.sin(relative)
            reach = self.stop_distance(target) ** 2 - lateral ** 2
            travel = max(0., along - math.sqrt(max(0., reach)))
            for hazard in hazards:
                if hazard.crosses(actual, travel):
                    return hazard
        return None

    def movement_plan(self, scene, target, offset, yaw, now):
        if now < self.hazard_guard_until:
            return (), "이동 경로의 위험 후보 재확인 중"
        for heading in movement_options(wrap(target.angle - offset - yaw), self.movement_heading):
            hazard = self.path_hazard(scene.hazards, target, heading + offset, yaw)
            if hazard is None:
                return MOVE_KEYS[heading], None
        self.hazard_guard_until = now + HAZARD_RECHECK
        if hazard.bounds is None:
            return (), f"{hazard.kind} 범위 확인 불가 · 이동 정지"
        return (), f"{hazard.kind} 후보가 실제 이동 경로와 겹침"

    def turn(self, counts, now):
        self.io.yaw(self.hwnd, counts)
        degrees = counts * self.settings.sensitivity
        self.last_turn = (degrees, now)
        self.yaw.sent(now, degrees)
        return degrees

    def scan(self, scene, now, recovering=False):
        if self.waiting_for_respawn_target:
            self.respawn_candidate = None
            self.release()
            lead = (self.yaw.position - self.frame_yaw) * self.scan_direction
            self.yaw.aim(self.scan_direction * max(0., 6. - lead))
            self.output("부활 후 제자리 탐색 · 몬스터 확인 대기")
            return
        if not self.scanning:
            self.scanning = True
            self.scan_origin = self.yaw.position
        swept = (self.yaw.position - self.scan_origin) * self.scan_direction
        remaining = 540. - swept
        tolerance = max(.5, abs(self.settings.sensitivity))
        if remaining <= tolerance:
            self.yaw.cancel()
            if abs(self.yaw.position - self.frame_yaw) > tolerance:
                self.release()
                self.output("후방 도달 · 회전 후 촬영된 화면 대기")
                return
            # Only advance into a newly observed clear view, in short renewable leases.
            if (not scene.view_obstructed and now >= self.hazard_guard_until
                    and not any(h.crosses(self.yaw.position - self.frame_yaw, 1.) for h in scene.hazards)):
                if self.relocate_left > 0:
                    self.release("W")
                    if "W" not in self.held:
                        self.io.key(self.hwnd, "W", True)
                        self.held.add("W")
                    self.motion_at = self.relocate_at = now
                    self.release_at = now + min(self.relocate_left, MOVE_LEASE)
                    self.output("360° 탐색 + 180° 회전 완료 · 후방으로 짧게 이동")
                    return
            # If the rear is blocked, skip this walk and begin a new sweep here.
            self.scan_origin = self.yaw.position
            self.relocate_left = .35
            remaining, swept = 540., 0.
        self.release()
        self.yaw.aim(self.scan_direction * min(MAX_YAW_FROM_FRAME, remaining))
        reason = "카메라 가림·정체 · 시야 복구 회전" if recovering else "주변 탐색 · 제자리 회전"
        self.output(f"{reason} · {max(0, swept):.0f}/540°")

    def recover(self, scene, target, now):
        self.remember(target, now + 2.)
        self.clear_target()
        self.tracking_command = False
        self.recover_until = now + .65
        self.scan(scene, now, recovering=True)

    def wait_for_target(self, now):
        self.range_at = None
        self.yaw.cancel()
        self.release()
        reason = "Special 잠금 유지 · 재탐지 중" if self.target.kind == SPECIAL else "목표 유실 · 재탐지 중"
        self.output(reason, self.target, lost=now - self.seen)

    def pause_for_frame(self, problem, scene, now):
        if self.frame_gap_started is None:
            self.frame_gap_started = now
        kind = problem.split(" · ", 1)[0]
        changed = kind != self.frame_gap_kind
        if changed:
            self.frame_gap_kind = kind
            if self.frame_size and self.io.focused(self.hwnd) and hasattr(self.io, "sample_cursor"):
                self.io.sample_cursor(self.hwnd, self.frame_size, "frame-pause")
            LOG.info("화면 대기 시작: %s · 처리 %s · 갱신 %s", problem,
                     scene.processing_time if scene else None, scene.publish_interval if scene else None)
        self.suspend_motion(now)
        seconds = int(now - self.frame_gap_started)
        self.output(f"{problem} · 복구 대기 {seconds}초", self.target)

    def cursor_ok(self, scene, now):
        sample = getattr(self.io, "sample_cursor", None)
        if sample is None:
            return True
        if now < self.cursor_due:
            return self.cursor_stable >= 3 and self.drift_since is None
        self.cursor_due = now + .12
        if self.cursor_first_check is None:
            self.cursor_first_check = now
        point = sample(self.hwnd, scene.frame.size, "hunt")
        if point is None:
            if self.drift_since is None:
                self.drift_since = now
            return False
        if self.cursor_reference is None:
            self.cursor_reference = point
        delta = math.dist(point, self.cursor_reference)
        if self.cursor_stable < 3:
            if delta > 3:
                self.cursor_reference, self.cursor_stable = point, 0
            self.cursor_stable += 1
            if self.cursor_stable < 3:
                if now - self.cursor_first_check > 1.2:
                    self.stop("사냥 시작 전 시프트락 커서가 안정되지 않음")
                return False
        elif delta > max(6, min(scene.frame.size)*.01):
            if self.drift_since is None:
                self.drift_since = now
            return False
        self.drift_since = None
        return True

    def release_popup(self):
        if self.popup_down:
            self.io.left_button(self.hwnd, "left", False)
            self.popup_down = False

    def release_shift(self):
        if self.shift_down:
            self.io.key(self.hwnd, "Shift", False)
            self.shift_down = False

    def refresh_shiftlock(self, scene, now):
        interval = self.settings.shift_interval
        if not interval or self.shift_due is None or now < self.shift_due:
            return False
        self.input_ready = self.tracking_command = self.motion_permitted = False
        self.yaw.cancel()
        self.release()
        self.range_at = None
        self.output("시프트락 갱신 · Shift 두 번")
        if self.shift_down or not self.weapon_idle or scene.captured < self.shift_after:
            return True
        if self.shift_taps == 2:
            self.shift_taps = 0
            due = self.shift_started + interval
            self.shift_due = due if due > now else now + interval
            self.cursor_due = now
            return False
        if self.io.modifier_active():
            return True
        self.io.key(self.hwnd, "Shift", True)
        self.shift_down = True
        if self.shift_taps == 0:
            self.shift_started = now
        self.shift_taps += 1
        self.shift_up_at = now + .05
        return True

    def suspend_motion(self, now):
        if self.state_paused_at is None:
            self.state_paused_at = now
        self.input_ready = self.tracking_command = self.motion_permitted = False
        self.range_at = None
        self.yaw.cancel()
        self.release()

    def shift(self, now, hold):
        if self.shift_down or not self.weapon_idle or self.io.modifier_active():
            return False
        self.io.key(self.hwnd, "Shift", True)
        self.shift_down = True
        self.shift_up_at = now + hold
        return True

    def cursor_lock_confirmed(self, scene, point, before):
        reference = self.cursor_reference
        if point is None:
            return False
        confined = self.io.cursor_confined()
        if reference is None:
            # Startup can encounter a popup before the usual reference can be sampled.
            reference = (scene.frame.size[0]/2, scene.frame.size[1]/2)
        tolerance = max(6, min(scene.frame.size)*.01)
        recentered = before is not None and math.dist(before, reference) > tolerance
        return math.dist(point, reference) <= tolerance and (confined or recentered)

    def recover_cursor(self, scene, now, from_popup=False):
        self.suspend_motion(now)
        self.output(f"시프트락 커서 복구 · {self.recovery_attempts}/3")
        if self.shift_down or not self.weapon_idle or scene.captured < self.shift_after:
            return
        point = self.io.client_cursor(self.hwnd)
        if self.recovery_attempts:
            if self.cursor_lock_confirmed(scene, point, self.recovery_before):
                if self.recovery_checked is None:
                    self.recovery_checked = scene.captured
                    return
                if scene.captured - self.recovery_checked < .08:
                    return
                self.recovery_attempts = 0
                self.drift_since = None
                self.cursor_due = now
                if from_popup:
                    self.popup_name = None
                    self.shift_due = now + self.settings.shift_interval if self.settings.shift_interval else None
                self.last = scene.captured
                self.output("시프트락 복구 확인 · 새 사냥 화면 대기")
                return
            self.recovery_checked = None
            if scene.captured < self.shift_after + .20:
                return
            if self.recovery_attempts >= 3:
                label = "팝업 종료 후 시프트락" if from_popup else "시프트락 커서"
                self.stop(f"{label} 복구 실패 · 3회 입력 후 고정 위치를 확인하지 못함")
                return
        # Hold through several render ticks, then let the game consume a release.
        if self.shift(now, .18):
            self.recovery_before = point
            self.recovery_checked = None
            self.recovery_attempts += 1

    def handle_popup(self, scene, now):
        self.suspend_motion(now)
        popup = scene.popup
        if not self.popup_name:
            self.popup_started = now
        if popup and popup.name != self.popup_name:
            self.release_popup()
            if self.cursor_stable < 3:
                self.cursor_reference = self.cursor_first_check = None
                self.cursor_stable = 0
            if hasattr(self.io, "sample_cursor"):
                self.io.sample_cursor(self.hwnd, scene.frame.size, "popup-enter")
            self.popup_name = popup.name
            self.popup_phase = "probe"
            self.popup_unlocked = False
            self.recovery_attempts = 0
            self.popup_tries = 0
            self.popup_after = self.popup_clear = 0.
        if now - self.popup_started > 6 and self.popup_phase != "restore":
            self.stop(f"{self.popup_name} 자동 닫기 실패 · X 또는 정상 게임 화면 확인 시간 초과")
            return
        if scene.captured <= self.last:
            return
        self.last = scene.captured
        if not popup:
            self.release_popup()
            if (scene.captured <= self.popup_after or not scene.anchor_valid
                    or scene.view_obstructed):
                self.popup_clear = 0.
                return
            if not self.popup_clear:
                self.popup_clear = scene.captured
            elif scene.captured - self.popup_clear >= .15:
                self.popup_phase = "restore"
                if not self.recovery_attempts and not self.shift_down and self.cursor_lock_confirmed(
                        scene, self.io.client_cursor(self.hwnd), getattr(self, "popup_point", None)):
                    self.popup_name = None
                    self.cursor_due = now
                    self.output("팝업 닫힘 · 시프트락 확인 · 새 화면 대기")
                    return
                self.recover_cursor(scene, now, from_popup=True)
            return
        self.popup_clear = 0.
        self.output(f"{popup.name} · 사냥 일시정지 · X 확인 ({self.popup_tries}/3)")
        if (not self.popup_available or self.popup_down or self.shift_down or
                scene.captured <= max(self.popup_after, self.shift_after)):
            return
        point = popup.button
        if not point:
            return
        if self.popup_phase in ("probe", "aim", "restore"):
            if self.popup_phase == "restore":
                self.recovery_attempts = 0
                self.popup_unlocked = False
                self.popup_phase = "aim"
            if self.popup_tries >= 3:
                self.stop(f"{popup.name} 닫기 실패 · X 위치·클릭 확인 3회 시도")
                return
            self.popup_tries += 1
            self.popup_point = point
            self.popup_origin = self.io.client_cursor(self.hwnd)
            if self.io.cursor_confined() and not self.popup_unlocked:
                self.output(f"{popup.name} · 시프트락 해제 후 커서 이동 확인")
                if self.shift(now, .05):
                    self.popup_unlocked = True
                    self.popup_tries -= 1
                return
            x, y = point
            self.io.popup_move(self.hwnd, (x+1 if x+1 < scene.frame.width else x-1, y), scene.frame.size)
            self.popup_phase = "center"
        elif math.dist(self.popup_point, point) > 3:
            self.popup_phase = "aim"
        elif self.popup_phase == "center":
            current = self.io.client_cursor(self.hwnd)
            if current is None or math.dist(point, current) > 3:
                # A probe that left the cursor at its established lock position can
                # justify one unlock when Roblox centers without a Win32 clip.
                if (not self.popup_unlocked and current is not None and self.cursor_reference is not None
                        and self.popup_origin is not None and math.dist(current, self.popup_origin) <= 2
                        and math.dist(current, self.cursor_reference) <= 3):
                    if self.shift(now, .05):
                        self.popup_unlocked = True
                self.popup_phase = "aim"
                return
            self.io.popup_move(self.hwnd, point, scene.frame.size)
            self.popup_phase = "click"
        else:
            current = self.io.client_cursor(self.hwnd)
            self.popup_phase = "aim"
            if current and math.dist(point, current) <= 2:
                self.io.left_button(self.hwnd, "left", True)
                self.popup_down = True
                self.popup_up_at = now + .035
                self.popup_after = now + .3
                return
        self.popup_after = now + .02

    def observe_range(self, target, scene, now):
        if self.target is None:
            self.target_started = now
        policy = self.settings.targets[target.kind]
        resume = self.settings.special_resume if target.kind == SPECIAL else policy.approach + RANGE_MARGIN
        was_in_range = self.in_range
        self.in_range = target.distance <= (resume if was_in_range else policy.approach)
        if was_in_range and not self.in_range:
            self.best_distance = math.inf
            self.walk_total = 0.
            if target.kind == SPECIAL:
                self.best_angle = math.inf
                self.yaw_total = 0.
        if self.in_range:
            if self.range_at is not None:
                elapsed = scene.captured - self.range_at
                if 0 < elapsed <= YAW_MAX_AGE:
                    self.range_time += elapsed
            self.range_at = scene.captured
        else:
            self.range_at = None
        return self.in_range and self.range_time >= policy.hold

    def tick(self, scene, now, capture_health=None):
        if self.shift_down and (not self.mode or now >= self.shift_up_at):
            self.release_shift()
            self.shift_after = now + .06
        if self.mode and self.relocate_at is not None:
            self.relocate_left -= max(0., min(now, self.release_at) - self.relocate_at)
            self.relocate_at = now if now < self.release_at and self.held else None
        if self.popup_down and (not self.mode or now >= self.popup_up_at):
            self.release_popup()
        if self.held:
            self.walk_total += max(0., now - self.motion_at) * self.speed_bound
            self.motion_at = now
        if self.held and (not self.mode or now >= self.release_at):
            self.motion_permitted = False
            self.release()
            state, target, yaw, _, lost, value = self.report
            self.output(state, target, yaw, lost, value)
        if not self.mode:
            return
        if not self.io.focused(self.hwnd):
            if self.await_focus and now - self.born < 6:
                return
            self.stop("Roblox 포커스 상실")
            return
        if self.await_focus:
            self.await_focus = False
            self.focused_at = now
        if self.io.manual_movement(self.held):
            self.stop("사용자 이동 입력 · 자동 제어 종료")
            return
        if self.mode == "calibrate" and now - self.born > 18:
            self.stop("감도 보정 시간 초과")
            return
        calibrating = self.mode == "calibrate"
        # Extra time is only available after the controller accepted this exact capture fresh.
        max_age = CALIBRATION_MAX_AGE if calibrating else YAW_MAX_AGE
        if (not calibrating and scene and self.input_ready and self.last == scene.captured
                and capture_health is not None and scene.frame is not None):
            last_grab, geometry = capture_health
            if (geometry == (scene.hwnd, scene.frame.size) and last_grab > scene.captured
                    and now - last_grab < YAW_MAX_AGE):
                max_age = min(MAX_CONTROL_AGE, scene.control_age)
        problem = frame_problem(scene, self.hwnd, self.focused_at, now, max_age)
        if problem is None and not scene.hazards_checked:
            problem = "프레임 지연 · 안전 검사된 새 화면 대기"
        if problem:
            if self.popup_name and self.popup_gap is None:
                self.popup_gap = now
            if self.shift_down:
                self.release_shift()
                self.shift_after = now + .06
            self.release_popup()
            if not calibrating:
                self.pause_for_frame(problem, scene, now)
            elif now - (self.last if self.frame_size else self.focused_at) > CALIBRATION_FRAME_GRACE:
                self.stop(f"감도 보정 · {problem}")
            return
        if not calibrating and self.frame_gap_started is not None and scene.captured <= self.last:
            self.pause_for_frame("프레임 지연 · 갱신된 화면 대기", scene, now)
            return
        if self.frame_size and self.frame_size != scene.frame.size:
            self.stop("게임 창 크기 변경 · 자동 제어 종료")
            return
        self.frame_size = scene.frame.size
        if self.popup_gap is not None:
            self.popup_started += now - self.popup_gap
            self.popup_gap = None
        if scene.popup or self.popup_name:
            if self.shift_taps:
                self.stop("팝업 감지 · Shift 갱신 중지")
                return
            if calibrating:
                self.stop("팝업 감지 · 감도 보정 중지")
                return
            self.handle_popup(scene, now)
            return
        if (not calibrating and scene.anchor_valid and not self.recovery_attempts and
                self.drift_since is None and self.refresh_shiftlock(scene, now)):
            return
        if not calibrating and (self.recovery_attempts or not self.cursor_ok(scene, now)):
            if self.mode and (self.recovery_attempts or
                    self.drift_since is not None and now - self.drift_since >= .8):
                self.recover_cursor(scene, now)
                return
            self.suspend_motion(now)
            self.last = scene.captured
            if self.mode:
                self.output("시프트락 커서 이탈 · 입력 일시정지" if self.cursor_stable >= 3
                            else "시프트락 커서 기준 확인 중")
            return
        if not calibrating and not self.input_ready and scene.captured <= self.last:
            return
        if not scene.anchor_valid:
            self.stop("발밑 투영 무효")
            return
        fresh = scene.captured > self.last
        if calibrating:
            if fresh and scene.captured >= self.next_capture:
                self.last = scene.captured
                self.calibrate(scene)
            return
        if self.state_paused_at is not None:
            paused = now - self.state_paused_at
            self.state_paused_at = None
            if self.target:
                self.seen += paused
                self.target_started += paused
            if self.blocked_since is not None:
                self.blocked_since += paused
        if self.frame_gap_started is not None:
            LOG.info("유효 프레임 수신 재개 · 대기 %.0fms", (now - self.frame_gap_started) * 1000)
            self.frame_gap_started = None
            self.frame_gap_kind = None
        self.input_ready = True
        if self.settings.shift_interval and self.shift_due is None:
            self.shift_due = now + self.settings.shift_interval
        if fresh:
            self.last = scene.captured
            self.frame_yaw = self.yaw.at_capture(scene.captured)
            self.update_target(scene, now)
        self.drive(scene, now, fresh)

    def update_target(self, scene, now):
        self.tracking_command = False
        self.motion_permitted = False
        self.recent = [(m, expiry) for m, expiry in self.recent if expiry > now]
        if self.target and self.target.kind == SPECIAL:
            policy = self.settings.targets[SPECIAL]
            if now - self.target_started >= policy.hold + policy.loss + 4.:
                self.remember(self.target, now + 2., self.target_frame_yaw)
                self.clear_target()
            elif now - self.seen >= policy.loss:
                self.clear_target()
        obstructed = scene.view_obstructed
        self.obstructed_frames = self.obstructed_frames + 1 if obstructed else 0
        if (obstructed and self.target and self.target.kind == SPECIAL and
                now - self.seen < self.settings.targets[SPECIAL].loss):
            self.wait_for_target(now)
            return
        if self.obstructed_frames >= 2:
            if self.target:
                self.clear_target()
            self.scan(scene, now, recovering=True)
            return
        if obstructed:
            self.respawn_candidate = None
            self.yaw.cancel()
            self.release()
            self.output("카메라 가림 후보 · 다음 화면 확인", self.target)
            return
        if (now < self.recover_until and
                self.choose(scene.monsters, scene.hazards, now) is None):
            self.scan(scene, now, recovering=True)
            return

        target = self.choose(scene.monsters, scene.hazards, now)
        if target is None and self.target is not None:
            if now - self.seen < self.settings.targets[self.target.kind].loss:
                self.wait_for_target(now)
                return
            self.clear_target()
            target = self.choose(scene.monsters, scene.hazards)
        while target is not None and self.observe_range(target, scene, now):
            # Exposure in range is a handoff cue, not evidence of a kill.
            self.remember(target, now + 1.25)
            self.clear_target()
            target = self.choose(scene.monsters, scene.hazards)
        if target is None:
            self.scan(scene, now)
            return

        if self.waiting_for_respawn_target:
            previous = self.respawn_candidate
            bearing = wrap(target.angle + self.frame_yaw)
            self.respawn_candidate = (target, bearing, scene.captured)
            same = (previous is not None and 0 < scene.captured-previous[2] <= .5
                    and target.kind == previous[0].kind and abs(wrap(bearing-previous[1])) <= 12
                    and abs(target.distance-previous[0].distance) <= .45)
            if not same:
                self.yaw.cancel()
                self.release()
                self.output("부활 후 몬스터 후보 · 다음 화면 확인")
                return
            self.waiting_for_respawn_target = False
            self.respawn_candidate = None

        self.scanning = False
        self.relocate_left = .35
        self.relocate_at = None
        self.target, self.seen, self.target_frame_yaw = target, now, self.frame_yaw
        if abs(target.angle) <= self.best_angle - ANGLE_PROGRESS:
            self.best_angle = abs(target.angle)
            self.yaw_total = 0.
        if target.distance <= self.best_distance - DISTANCE_PROGRESS:
            self.best_distance = target.distance
            self.walk_total = 0.
        error = wrap(target.angle - (self.yaw.position - self.frame_yaw))
        angle = abs(error)
        previous, turned_at = self.last_turn
        reversal = previous * error < 0 and now - turned_at < .30 and angle < YAW_REVERSAL_CONFIRM
        direction = 1 if error > 0 else -1
        confirming = reversal and self.pending_reversal != direction
        self.pending_reversal = direction if reversal else 0
        if not self.in_range and self.yaw_total >= YAW_WITHOUT_PROGRESS - abs(self.settings.sensitivity) and angle > 5:
            self.recover(scene, target, now)
            return
        limit = min(MAX_YAW_FROM_FRAME, max(0., YAW_WITHOUT_PROGRESS - self.yaw_total))
        self.yaw_confirming = confirming
        if angle <= 1.2 or confirming:
            self.yaw.cancel()
        else:
            self.yaw.aim(math.copysign(min(limit, angle), error))
        self.tracking_command = True
        stop_distance = self.stop_distance(target)
        self.motion_permitted = target.distance > stop_distance and not (target.kind == SPECIAL and self.in_range)
        self.move_at = now
        self.move_duration = max(.045, (target.distance - stop_distance) * .30)

    def drive(self, scene, now, fresh):
        counts = self.yaw.counts(now, self.settings.sensitivity, self.settings.gain, self.settings.max_counts)
        if not fresh and not counts:
            return
        if not self.tracking_command:
            if counts:
                self.turn(counts, now)
                if fresh:
                    self.output(self.report[0], yaw=counts)
            return
        target = self.target
        yaw = counts * self.settings.sensitivity
        offset = self.yaw.position - self.target_frame_yaw
        keys, blocked = self.movement_plan(scene, target, offset, yaw, now) if self.motion_permitted else ((), None)
        if blocked and target.kind == SPECIAL:
            if self.blocked_since is None:
                self.blocked_since = now
            elif now - self.blocked_since >= .45:
                self.release()
                self.remember(target, now + 2.)
                self.clear_target()
                self.tracking_command = False
                self.output(f"{blocked} · Special 잠금 해제")
                return
        elif fresh:
            self.blocked_since = None
        remaining = WALK_WITHOUT_PROGRESS - self.walk_total
        if keys and remaining < .02:
            self.recover(scene, target, now)
            return
        speed_bound = math.sqrt(2.) if len(keys) == 2 else 1.
        motion_deadline = min(self.move_at + MOVE_LEASE, self.move_at + self.move_duration / speed_bound,
                              now + remaining / speed_bound)
        if keys and motion_deadline <= now:
            self.motion_permitted = False
            keys = ()
        keep = self.held.intersection(keys)
        if keep and len(keep) != len(keys) and self.path_hazard(
                scene.hazards, target, KEY_HEADINGS[frozenset(keep)] + offset, yaw):
            keep.clear()
        changed = self.held != set(keys) or keep != self.held
        self.release(keep)
        if counts:
            self.yaw_total += abs(self.turn(counts, now))
        self.motion_at = perf_counter()
        for key in keys:
            if key not in self.held:
                self.io.key(self.hwnd, key, True)
                self.held.add(key)
        self.release_at = motion_deadline
        if fresh or changed:
            approach = "8방향 접근 중"
            if self.in_range and not keys:
                approach = f"{'Special 잠금 · ' if target.kind == SPECIAL else ''}범위 유지 {self.range_time:.2f}초"
            elif target.kind == SPECIAL and keys:
                approach = "Special 잠금 · 8방향 접근"
            reason = blocked or (approach if keys or self.in_range else "새 탐지 대기")
            if self.yaw_confirming:
                reason += " · 회전 반전 확인 중"
            self.output(reason, target, counts)

    def calibrate(self, scene):
        if self.cal_future is not None:
            if not self.cal_future.done():
                return
            try:
                sensitivity, _, details = self.cal_future.result()
            except (ValueError, RuntimeError) as exc:
                LOG.warning("감도 보정 실패: %s", exc)
                self.stop(f"자동 감도 보정 실패 · {exc} · 감도 직접 입력 가능")
                return
            self.stop("마우스 감도 보정 완료")
            self.output(f"마우스 감도 보정 완료 · {details}", sensitivity=sensitivity)
            return

        self.cal_frames.append(scene)
        self.next_capture = scene.captured + .04
        if self.cal_step == 0 and len(self.cal_frames) == 2:
            self.cal_baseline = tuple(self.cal_frames)
            self.calibration_turn(CAL_COUNTS)
        elif self.cal_step == 1 and len(self.cal_frames) == CAL_SAMPLES:
            self.cal_outward = (self.cal_baseline, tuple(self.cal_frames))
            self.cal_baseline = tuple(self.cal_frames[-2:])
            self.calibration_turn(-CAL_COUNTS)
        elif self.cal_step == 2 and len(self.cal_frames) == CAL_SAMPLES:
            self.cal_future = self.submit(measure_sensitivity, self.cal_outward,
                                          (self.cal_baseline, tuple(self.cal_frames)), CAL_COUNTS)
            self.output("감도 보정 · 양방향 측정 분석 중")

    def calibration_turn(self, counts):
        self.io.yaw(self.hwnd, counts)
        self.cal_frames = []
        self.cal_step += 1
        self.next_capture = perf_counter() + .16
        direction_name = "+ΔX" if counts > 0 else "−ΔX"
        self.output(f"감도 보정 · {direction_name} 회전 후 프레임 수집 중", yaw=counts)


class IdleJump:
    def __init__(self, io, now):
        self.io = io
        self.activity = now
        self.next_check = now
        self.input_tick = None
        self.held = None

    def release(self):
        if self.held is not None:
            self.io.key(self.held, "Space", False)
            self.held = None

    def tick(self, now, enabled, busy):
        if self.held is not None:
            if not enabled or busy or now >= self.release_at or not self.io.focused(self.held):
                self.release()
            return
        if now < self.next_check:
            return
        self.next_check = now + .25
        hwnd = self.io.focused_game()
        tick = self.io.input_timestamp()
        if self.input_tick is not None and tick != self.input_tick and hwnd:
            self.activity = now
        self.input_tick = tick
        self.activity = max(self.activity, self.io.last_activity)
        if (enabled and not busy and hwnd and now - self.activity >= IDLE_JUMP_SECONDS
                and not self.io.space_active() and not self.io.modifier_active()):
            self.io.key(hwnd, "Space", True)
            self.held = hwnd
            self.release_at = now + .06
            self.activity = now


def supervise(stop, commands, latest_scene, reports, io, popup_pause=None, entry_status=None,
              toggle_request=None, frame_metrics=None, input_log=None, capture_health=None, endings=None,
              idle_options=None, idle_status=None, runtime=None):
    from weapon_swap import WeaponSwap, open_input_log

    trace = listener = sink = None
    if input_log is not None:
        try:
            trace, listener, sink = open_input_log(input_log)
        except OSError as exc:
            LOG.warning("입력 진단 로그를 열지 못함: %s", exc)
        io.trace = trace
    measurements = ThreadPoolExecutor(max_workers=1, thread_name_prefix="yaw-calibration")
    tracker = Tracker(io, measurements.submit)
    swap = WeaponSwap(io, stop, popup_pause, entry_status, trace)
    swap_settings = swap_session = None
    # The GUI thread owns the user's one global start/stop binding.
    tracker.hardware_ready = True
    published = None
    session = 0
    hunt = None
    deadline = perf_counter()
    idle = IdleJump(io, deadline) if idle_options is not None else None
    try:
        if hasattr(io, "prepare_thread"):
            io.prepare_thread()
        while not stop.is_set():
            emergency = False
            emergency_reason = "단축키 중지"
            if (runtime is not None and runtime.emergency_enabled and runtime.kind is not None
                    and getattr(io, "emergency_pressed", lambda: False)()):
                emergency_reason = "긴급 정지 (F10)"
                runtime.stop(emergency_reason)
                emergency = True
            if toggle_request and toggle_request.is_set():
                toggle_request.clear()
                emergency = True
            if emergency:
                swap.cancel(emergency_reason)
            try:
                while True:
                    session, action, args = commands.get_nowait()
                    if action == "stop":
                        hunt = None
                        swap.cancel(args)
                        tracker.stop(args)
                    elif (not emergency and not stop.is_set()
                          and (runtime is None or runtime.permits(
                              session, "track" if action == "resume" else action, include_paused=True))):
                        hunt = None
                        swap.cancel("새 세션")
                        resumed = action == "resume"
                        if resumed:
                            action = "track"
                        else:
                            swap.reset_sequence()
                        hwnd, settings, *attack = args
                        if runtime is not None:
                            io.generation, io.mode = session, action
                        swap_settings = attack[0] if attack and action == "track" else None
                        swap_session = None
                        tracker.start(hwnd, settings, perf_counter(), action, resumed=resumed)
                        if action == "track":
                            hunt = (session, datetime.now().astimezone(), perf_counter())
            except Empty:
                pass
            except OSError as exc:
                tracker.mode = None
                tracker.output(str(exc))
            scene = latest_scene[0]
            try:
                if (runtime is not None and tracker.mode
                        and not runtime.permits(session, tracker.mode, include_paused=True)):
                    hunt = None
                    swap.cancel(runtime.reason)
                    tracker.stop(runtime.reason)
                if emergency:
                    hunt = None
                    tracker.stop(emergency_reason)
                elif runtime is not None and runtime.hunt_input_paused and tracker.mode == "track":
                    swap.cancel("무기 상태 확인 · 사냥 입력 일시정지")
                    now = perf_counter()
                    try:
                        if tracker.shift_down:
                            tracker.release_shift()
                            tracker.shift_after = now + .06
                        tracker.release_popup()
                        tracker.pause_for_frame("무기 상태 확인 · 사냥 입력 일시정지", scene, now)
                        tracker.last = now
                    except OSError as exc:
                        tracker.output(f"사냥 일시정지 · 키 해제 재시도 · {exc}")
                elif not stop.is_set():
                    reason = entry_status[0].stop_reason(tracker.born) if entry_status and tracker.mode else None
                    if reason:
                        swap.cancel(reason)
                        tracker.stop(reason)
                    else:
                        now = perf_counter()
                        if (idle and idle.held is not None and tracker.mode and scene and
                                scene.frame is not None and now-scene.captured < YAW_MAX_AGE):
                            idle.release()
                        if frame_metrics is not None and tracker.mode:
                            frame_metrics[0] = (scene.processing_time, scene.publish_interval,
                                                now - scene.captured if scene.frame is not None else None) if scene else (None, None, None)
                        if tracker.mode and scene and (scene.popup or tracker.popup_name):
                            swap.cancel("팝업 처리")
                            tracker.popup_available = not swap.running
                        if tracker.mode == "track":
                            tracker.weapon_idle = not swap.running
                        tracker.tick(scene, now, capture_health[0] if capture_health is not None else None)
            except Exception as exc:
                tracker.mode = None
                tracker.output(f"자동 입력 중단 · {exc}")
                # A pending release is retried on the next tick.
            try:
                error = swap.errors.get_nowait()
            except Empty:
                error = None
            if error and tracker.mode:
                swap.cancel("무기 스왑 입력 오류")
                try:
                    tracker.stop(f"무기 스왑 입력 중단 · {error}")
                except OSError as exc:
                    tracker.output(f"무기 스왑 입력 중단 · 키 해제 재시도 · {exc}")
            if (tracker.mode != "track" or not tracker.input_ready or stop.is_set() or swap.popup_pause.is_set()
                    or (runtime is not None and runtime.hunt_input_paused)):
                if swap_session is not None:
                    swap.cancel(tracker.report[0])
                    swap_session = None
            elif swap_settings and (swap_session != session or not swap.running):
                if swap.start(tracker.hwnd, swap_settings):
                    swap_session = session
            if runtime is not None and idle and (runtime.phase.value == "정지 처리 중"
                                                or runtime.recovery_blocks_idle or runtime.hunt_input_paused):
                try:
                    idle.release()
                except OSError:
                    pass
            if (runtime is not None and (not tracker.mode or runtime.hunt_input_paused)
                    and not tracker.held and not tracker.shift_down
                    and not tracker.popup_down and not swap.running and (not idle or idle.held is None)):
                runtime.acknowledge_release()
            state = (session, tracker.mode, tracker.report)
            if hunt and not tracker.mode and not stop.is_set():
                # Freeze the first terminal cause. Retry failed releases before handing off.
                if len(hunt) == 3:
                    hunt = (*hunt, tracker.report[0], datetime.now().astimezone(), perf_counter())
                swap.cancel("자동 종료")
                try:
                    tracker.release_shift()
                    tracker.release_popup()
                    tracker.release()
                except OSError:
                    pass
                if not tracker.held and not tracker.shift_down and not tracker.popup_down and not swap.running:
                    if endings is not None:
                        endings.put(hunt)
                    hunt = None
            if state != published and not (hunt and not tracker.mode):
                published = state
                reports.put(state)
            if idle:
                busy = bool(tracker.mode and (tracker.input_ready or tracker.mode == "calibrate" or tracker.await_focus))
                busy = bool(busy or tracker.popup_name or tracker.shift_down or tracker.shift_taps or tracker.recovery_attempts
                            or swap.running or swap.popup_pause.is_set() or tracker.held or tracker.popup_down)
                if runtime is not None and (runtime.recovery_blocks_idle or runtime.hunt_input_paused
                                             or runtime.kind in ("anchor", "reference", "sensitivity", "equipment", "pitch")
                                             or runtime.phase.value in ("준비 중", "정지 처리 중")):
                    busy = True
                try:
                    idle.tick(perf_counter(), idle_options[0], busy)
                except OSError:
                    if trace:
                        trace("idle jump input failed")
                if idle_status is not None:
                    idle_status[0] = (max(0, math.ceil(IDLE_JUMP_SECONDS + idle.activity - perf_counter()))
                                      if idle_options[0] and not busy else None)
            if tracker.mode == "track":
                deadline += CONTROL_PERIOD
                now = perf_counter()
                if now < deadline:
                    # Python 3.13 on Windows uses a high-resolution timer for sleep.
                    sleep(deadline - now)
                else:
                    deadline = now
            else:
                stop.wait(.008)
                deadline = perf_counter()
    finally:
        swap.cancel("프로그램 종료")
        try:
            tracker.mode = None
            while tracker.held or tracker.popup_down or tracker.shift_down or (idle and idle.held is not None):
                try:
                    if idle:
                        idle.release()
                    tracker.release_shift()
                    tracker.release_popup()
                    tracker.release()
                except OSError:
                    sleep(.025)
        finally:
            try:
                swap.close()
            finally:
                measurements.shutdown(wait=False, cancel_futures=True)
                if listener is not None:
                    listener.stop()
                    sink.close()

