"""Latest-frame-only equipment diagnostics, isolated from inference and all input."""
from dataclasses import dataclass
import logging
from logging.handlers import RotatingFileHandler
from threading import Event, Lock, Thread
from time import perf_counter

import numpy as np

from equipment_recovery import EquipmentRecovery, PitchRecoveryError, RecoveryCancelled, RecoveryError, ShiftLockRecoveryError
from inventory_detection import inspect_inventory, recovery_inventory, refine_occupied
from runtime_session import Phase
from weapon_detection import RefinementQueue, WeaponMatcher, label_pixels

CHECK_PERIOD = .2  # Candidate cadence, measured by tests/benchmark_equipment.py.
HUD_TRANSITION = .4


def hotbar_labels_visible(frame, slots):
    # Roblox dims the key labels under its Esc/respawn menu, even when the
    # translucent hotbar is still visible and its geometry matches.
    visible = 0
    for slot in slots:
        x, y, right, bottom = slot.box
        visible += np.count_nonzero(label_pixels(frame, slot) >= 195) >= max(2, round((right-x)*(bottom-y)/700))
    return visible > len(slots)//2


@dataclass(frozen=True)
class EquipmentStatus:
    generation: int = 0
    captured: float = 0.
    matches: tuple = ()
    slots: tuple = ()
    image: object = None
    available: bool = False
    reason: str = "하단 무기 슬롯 확인 대기"
    state: str = "장착 무기 확인 대기"
    lost: int = 0
    lost_seconds: float = 0.
    duration_ms: float = 0.
    armed: bool = False


class LossWatch:
    """Require a fresh negative check after a continuous confirmed absence."""
    def __init__(self):
        self.armed = False
        self.baseline = ()
        self.previous = None
        self.first_confirmed = {}

    def arm(self, identifiers=()):
        self.baseline = tuple(identifiers)
        self.armed = bool(self.baseline)
        self.hold()

    def hold(self):
        self.previous = None
        self.first_confirmed.clear()

    def observe(self, matches, captured, setup, available=True, *, checked=None):
        if not available:
            self.hold()
            return "판정 보류", 0, 0.
        if not self.armed:
            state = "장착 무기 확인 대기" if setup.slots else "감시할 추가 무기 없음"
            return state, 0, 0.
        observed = dict.fromkeys(self.baseline)
        observed.update((m.identifier, m.present) for m in matches if m.identifier in observed)
        if self.previous is not None and (captured <= self.previous or captured-self.previous > CHECK_PERIOD*3):
            self.hold()
        self.previous = captured
        missing = {name for name, present in observed.items() if present is False}
        pending = any(present is None for present in observed.values())
        self.first_confirmed = {name: self.first_confirmed.get(name, captured) for name in missing}
        if not missing:
            return ("무기 정밀 검사 중" if pending else "정상"), 0, 0.
        checked = checked or {}
        elapsed = max(captured-start for start in self.first_confirmed.values())
        if not pending and any(checked.get(name, captured)+1e-9 >= start+setup.lost_seconds
                               for name, start in self.first_confirmed.items()):
            return "사망 감지", len(missing), elapsed
        return "사망 의심", len(missing), elapsed


class EquipmentMonitor:
    def __init__(self, weapons, source, runtime, setup, log_path, inputs=None, obstructed=None, pitch_settings=None):
        self.source, self.runtime, self.setup = source, runtime, setup
        self.matcher = WeaponMatcher(weapons)
        self.catalog = tuple(self.matcher.templates)
        self.candidate = None
        self.candidate_count = 0
        self.lock = Lock()
        self.status = EquipmentStatus()
        self.watch = LossWatch()
        self.refinement = RefinementQueue()
        self.closing = Event()
        self.manual_pause = False
        self.hud_transition_until = 0.
        self.overlay_open = False
        self._keys = set()
        self._epoch = None
        self._window = None
        self._seen = None
        self.recovery_state = ""
        self.recovery_cause = "사망 감지"
        self._forced = None
        self.obstructed = obstructed
        self.checks = 0
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self.logger = logging.Logger("equipment", logging.INFO)
        self.sink = RotatingFileHandler(log_path, maxBytes=1024*1024, backupCount=2, encoding="utf-8")
        self.sink.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        self.logger.addHandler(self.sink)
        self.recovery = EquipmentRecovery(runtime, inputs, source, self.matcher, self.closing,
                                          self.report_recovery, pitch_settings) if inputs else None
        self.thread = Thread(target=self.run, name="snow-equipment", daemon=True)

    def report_recovery(self, message):
        self.recovery_state = message
        self.logger.info("recovery cause=%s generation=%s state=%s", self.recovery_cause, self.runtime.generation, message)

    def request_forced_recovery(self):
        with self.lock:
            setup = self.setup
            order = setup.selected
            if not self.recovery or not order or not all(name in self.matcher.templates for name in order):
                return None
            with self.runtime.lock:
                raw = self.source() if self.runtime.phase == Phase.HUNT else None
                if self.runtime.phase == Phase.HUNT and (not raw or not raw.hwnd):
                    return None
                ticket = self.runtime.request_forced_recovery()
                if ticket is not None:
                    self._forced = ticket, raw.hwnd if raw else None, setup
                    self.recovery_state = "강제 사망 복구 테스트 · Roblox에 포커스를 주세요 (8초)"
                return ticket

    def await_recovery_frame(self, ticket, hwnd):
        self.report_recovery("강제 사망 복구 테스트 · Roblox에 포커스를 주세요 (8초)")
        deadline = perf_counter()+8.
        while perf_counter() < deadline:
            if self.closing.is_set() or not self.runtime.recovery_current(ticket):
                raise RecoveryCancelled()
            raw = self.source()
            if (raw and raw.frame is not None and raw.generation == ticket.generation
                    and raw.capture_status == "연결됨" and 0 <= perf_counter()-raw.captured < .2
                    and (hwnd is None or raw.hwnd == hwnd) and self.recovery.io.focused(raw.hwnd)
                    and not self.recovery.io.modifier_active()):
                return raw
            self.closing.wait(.035)
        raise RecoveryError("Roblox 포커스 또는 최신 클라이언트 화면 확인 시간 초과")

    def recover(self, ticket, raw, setup, *, forced=False, hwnd=None):
        if not forced:
            with self.runtime.lock:
                if not self.recovery.io.focused(raw.hwnd) or not self.runtime.begin_recovery(ticket):
                    return
        self.recovery_cause = "강제 테스트" if forced else "사망 감지"
        try:
            self.report_recovery(f"{self.recovery_cause} · 이동, 카메라 및 무기 스왑 중단")
            if forced:
                raw = self.await_recovery_frame(ticket, hwnd)
            verified = self.recovery.run(ticket, raw, setup, forced=forced)
            self.recovery.active()
            if ticket.kind == "recovery":
                if not self.runtime.complete_standalone_recovery(ticket):
                    raise RecoveryCancelled()
                self.report_recovery("강제 사망 복구 테스트 완료 · 자동 사냥 정지 상태 유지")
            else:
                with self.lock, self.runtime.lock:
                    new_ticket = self.runtime.resume_hunt(
                        ticket, (raw.hwnd, raw.frame.size))
                    if not new_ticket:
                        raise RecoveryCancelled()
                    self.reset_context(new_ticket.generation, raw.hwnd)
                    self.watch.arm(match.identifier for match in verified if match.present is True)
                self.report_recovery(self.runtime.reason)
        except RecoveryCancelled:
            self.report_recovery("사용자 중지 · 복구 종료")
        except (RecoveryError, OSError, ValueError) as exc:
            with self.runtime.lock:
                if self.runtime.recovery_current(ticket):
                    stage = "부활 피치 보정" if isinstance(exc, PitchRecoveryError) else (
                        "시프트락 복원" if isinstance(exc, ShiftLockRecoveryError) else "사망 후 복구")
                    self.report_recovery(f"{stage} 실패 · {exc}")
                    self.runtime.stop(self.recovery_state)
        except Exception as exc:
            self.logger.exception("recovery worker failed")
            with self.runtime.lock:
                if self.runtime.recovery_current(ticket):
                    self.report_recovery(f"사망 후 복구 실패 · {type(exc).__name__}: {exc}")
                    self.runtime.stop(self.recovery_state)
        finally:
            self.runtime.finish_recovery()

    def configure(self, setup):
        with self.lock:
            if self.setup.slots != setup.slots:
                self.watch.arm()
                self.refinement.clear()
            else:
                self.watch.hold()
            self.setup = setup
            self.candidate = None
            self.candidate_count = 0

    def pause(self, value):
        with self.lock:
            self.manual_pause = value
            if value:
                self.watch.hold()

    def overlay_keys(self):
        import ctypes
        current = {vk for vk in (0xC0, 0x1B) if ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000}
        pressed = current-self._keys
        if pressed:
            self.hud_transition_until = perf_counter()+HUD_TRANSITION
            if self._window and (not self.recovery or self.recovery.io.focused(self._window)):
                self.overlay_open = True
        self._keys = current

    def reset_context(self, epoch, window):
        self.watch = LossWatch()
        self.refinement.clear()
        self._window, self._epoch = window, epoch
        self._seen = None
        self.overlay_open = False
        self.candidate, self.candidate_count = None, 0
        self.recovery_state = ""

    def sync_context(self, ticket, raw):
        # Capture failures can temporarily report both a null HWND and frame.
        # Never carry a baseline to a different game window.
        epoch = ticket.generation
        window = raw.hwnd if (raw and raw.frame is not None and raw.generation == ticket.generation
                              and raw.capture_status == "연결됨" and 0 <= perf_counter()-raw.captured < .3) else None
        if window and self._window and window != self._window and self.watch.armed and ticket.kind == "hunt":
            self.runtime.stop("Roblox 창 변경 · 새 장착 상태를 확인하려면 사냥을 다시 시작하세요.")
        if epoch != self._epoch or (window and self._window and window != self._window):
            self.reset_context(epoch, window)
        if window:
            self._window = window

    def observed_loadout(self, matches, available, active_slots):
        # The initial baseline comes from actual weapons in the active slots.
        present = {match.slot: match.identifier for match in matches
                   if match.present is True and match.slot in active_slots}
        observation = tuple(sorted(present.items())) if available and present.keys() == set(active_slots) else None
        if observation != self.candidate:
            self.candidate, self.candidate_count = observation, 0
        if not observation:
            return None
        self.candidate_count += 1
        return present if self.candidate_count >= 3 else None

    def run(self):
        try:
            import ctypes
            kernel = ctypes.windll.kernel32
            kernel.GetCurrentThread.restype = ctypes.c_void_p
            kernel.SetThreadPriority.argtypes = (ctypes.c_void_p, ctypes.c_int)
            kernel.SetThreadPriority(kernel.GetCurrentThread(), -1)
            last_logged = None
            last_log_at = 0.
            while not self.closing.is_set():
                began = perf_counter()
                ticket = self.runtime.ticket()
                raw = self.source()
                with self.lock:
                    setup = self.setup
                    forced, self._forced = self._forced, None
                if forced:
                    test_ticket, hwnd, test_setup = forced
                    self.recover(test_ticket, None, test_setup, forced=True, hwnd=hwnd)
                    continue
                if (ticket.kind not in ("hunt", "equipment") or self.runtime.phase == Phase.RECOVERY
                        or not self.runtime.current(ticket)):
                    self.closing.wait(CHECK_PERIOD)
                    continue
                self.overlay_keys()
                with self.lock:
                    self.sync_context(ticket, raw)
                    active_slots = setup.slots
                    names = (self.watch.baseline if self.watch.armed else self.catalog) if active_slots else ()
                available = bool(raw and raw.frame is not None and raw.generation == ticket.generation
                                 and 0 <= perf_counter()-raw.captured < .3 and raw.capture_status == "연결됨")
                inventory_open = False
                paused = self.manual_pause
                transitioning = began < self.hud_transition_until or (available and raw.captured < self.hud_transition_until)
                if not available or paused or transitioning:
                    matches, slots, image = (), (), None
                    reason = ("사용자가 검사를 보류함" if paused else
                              "Roblox 메뉴 또는 인벤토리 전환 · 판정 보류" if transitioning else
                              "창·캡처·최신 화면 확인 불가")
                    available = False
                    captured = raw.captured if raw else 0.
                elif raw.captured == self._seen:
                    self.closing.wait(CHECK_PERIOD)
                    continue
                else:
                    captured = raw.captured
                    if self._seen is not None and captured-self._seen > CHECK_PERIOD*3:
                        self.refinement.clear()
                    self._seen = captured
                    self.matcher.context = raw.hwnd
                    def refine(names, crops, threshold):
                        if not self.watch.armed:
                            return refine_occupied(self.refinement, names, crops, threshold, captured, began, self.matcher)
                        return self.refinement.inspect(names, crops, threshold, captured, began, self.matcher)
                    matches, slots, image, reason = self.matcher.inspect(raw.frame, names, setup.threshold,
                                                                         refine=refine, stable_only=True,
                                                                         active_slots=active_slots)
                    available = bool(slots)
                    if not slots:
                        reason = "핫바 위치 확인 불가 · " + reason
                    latest = self.source()
                    if available and not self.matcher.locator.cached:
                        available, reason = False, "하단 슬롯 재검출 · 새 화면 확인 대기"
                    elif (not latest or latest.frame is None or latest.generation != ticket.generation
                            or latest.hwnd != raw.hwnd or latest.frame.size != raw.frame.size
                            or latest.capture_status != "연결됨" or perf_counter()-captured >= .3):
                        available, reason = False, "검사 중 화면 지연 · 판정 보류"
                    checking_loss = not self.watch.armed or any(match.present is not True for match in matches)
                    if available and len(slots) in (9, 10):
                        relevant = tuple(slot for slot in slots if slot.number in (1, 2, *active_slots))
                        labels_visible = hotbar_labels_visible(raw.frame, relevant)
                        locator = self.matcher.locator
                        # An ESC overlay darkens the same glyphs together.
                        # Missing geometry or labels alone are not menu evidence.
                        labels_dimmed = not labels_visible and sum(
                            locator.label_matches(raw.frame, slot, brightness=85)
                            for slot in relevant) > len(relevant)//2
                        inventory = (recovery_inventory(raw.frame, slots)[0] if checking_loss
                                     else inspect_inventory(raw.frame, slots)[0])
                        inventory_open = inventory == "open"
                        if inventory_open or labels_dimmed:
                            self.overlay_open = True
                        elif labels_visible and inventory == "closed":
                            self.overlay_open = False
                        if not labels_visible:
                            available, reason = False, "Roblox 메뉴 또는 흐린 무기창 · 판정 보류"
                        elif inventory_open or (checking_loss and inventory == "uncertain"):
                            available, reason = False, "인벤토리 또는 화면 가림 · 판정 보류"
                    if available and checking_loss:
                        if not inventory_open and self.obstructed and self.obstructed(raw.frame):
                            available, reason = False, "인벤토리 또는 화면 가림 · 판정 보류"
                        elif len(slots) in (9, 10) and latest is not raw:
                            locator = self.matcher.locator
                            if not locator.validate_monitor(latest.frame, active_slots):
                                available, reason = False, "최신 화면의 하단 슬롯 배치 변경 · 판정 보류"
                        if self.recovery and ticket.kind == "hunt" and not self.recovery.io.focused(raw.hwnd):
                            available, reason = False, "Roblox 창 포커스 상실 · 판정 보류"
                    self.checks += 1
                with self.lock:
                    if setup != self.setup or not self.runtime.current(ticket):
                        continue
                    available = available and not self.manual_pause
                    if not self.watch.armed:
                        loadout = self.observed_loadout(matches, available, active_slots)
                        if loadout:
                            self.watch.arm(loadout.values())
                    if (self.watch.armed and self.runtime.recovery_blocks_idle
                            and self.runtime.phase == Phase.PREPARING):
                        all_present = available and sum(match.present is True for match in matches) == len(active_slots)
                        with self.runtime.lock:
                            if self.runtime.phase == Phase.PREPARING and self.runtime.current(ticket):
                                self.runtime.recovery_loadout_ready = all_present
                    state, lost, seconds = self.watch.observe(matches, captured, setup, available,
                                                              checked=self.refinement.checked)
                    if ticket.kind == "hunt":
                        hold_input = self.overlay_open or transitioning or paused or state == "사망 감지"
                        self.runtime.pause_hunt_input(ticket, hold_input)
                    if not available:
                        matches = ()
                        self.refinement.clear()
                    self.status = EquipmentStatus(ticket.generation, captured, matches, slots, image,
                                                  available, reason, state, lost, seconds,
                                                  (perf_counter()-began)*1000, self.watch.armed)
                record = (ticket.generation, state, tuple((m.identifier, m.present, m.slot) for m in matches))
                if record != last_logged or perf_counter()-last_log_at >= 1.:
                    self.logger.info("generation=%s state=%s available=%s lost=%s seconds=%.3f reason=%s matches=%s",
                                     ticket.generation, state, available, lost, seconds, reason,
                                     [(m.identifier, round(m.score, 4), m.slot, m.present) for m in matches])
                    last_logged = record
                    last_log_at = perf_counter()
                if state == "사망 감지" and ticket.kind == "hunt" and self.recovery:
                    self.recover(ticket, raw, setup)
                self.closing.wait(max(.025, CHECK_PERIOD-(perf_counter()-began)))
        except Exception as exc:
            self.status = EquipmentStatus(reason=f"무기 검사 오류 · {type(exc).__name__}: {exc}", state="검사 중단")
            self.logger.exception("equipment worker stopped")
        finally:
            self.sink.close()
