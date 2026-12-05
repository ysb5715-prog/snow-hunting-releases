"""One lifecycle for GUI, capture, inference and independently scheduled input."""
from dataclasses import dataclass
from enum import Enum
from threading import Event, RLock
from time import perf_counter


class Phase(str, Enum):
    IDLE = "대기"
    PREPARING = "준비 중"
    CALIBRATION = "보정"
    TEST = "탐지 테스트"
    EQUIPMENT = "무기 검사"
    HUNT = "자동 사냥"
    RECOVERY = "사망 후 복구"
    STOPPING = "정지 처리 중"


@dataclass(frozen=True)
class Ticket:
    generation: int
    kind: str | None
    born: float


class RuntimeSession:
    def __init__(self, enabled=None):
        self.lock = RLock()
        self.enabled = enabled if enabled is not None else Event()
        self.phase = Phase.IDLE
        self.generation = 0
        self.kind = None
        self.born = 0.
        self.control_active = False
        self.hunt_input_paused = False
        self.emergency_enabled = True
        self.released = True
        self.recovery_blocks_idle = False
        self.recovery_active = False
        self.resume_geometry = None
        self.recovery_loadout_ready = False
        self.capture_inflight = self.inference_inflight = 0
        self.reason = "자동 사냥을 시작하거나 설정에서 보정을 진행하세요."
        self.captures = self.predictions = self.discarded = 0

    def ticket(self):
        with self.lock:
            return Ticket(self.generation, self.kind, self.born)

    def request(self, kind):
        with self.lock:
            if self.phase != Phase.IDLE:
                raise RuntimeError("이전 작업의 정지 처리가 끝나지 않았습니다.")
            if kind not in {"hunt", "test", "anchor", "reference", "sensitivity", "equipment", "pitch"}:
                raise ValueError(kind)
            self.generation += 1
            self.kind, self.born = kind, perf_counter()
            self.recovery_blocks_idle = False
            self.hunt_input_paused = False
            self.resume_geometry = None
            self.recovery_loadout_ready = False
            self.control_active = False
            self.released = False
            self.phase = (Phase.PREPARING if kind == "hunt" else Phase.TEST if kind == "test"
                          else Phase.EQUIPMENT if kind == "equipment" else Phase.CALIBRATION)
            self.enabled.set()
            return self.ticket()

    def current(self, ticket):
        with self.lock:
            return (ticket.generation == self.generation and ticket.kind == self.kind
                    and self.phase not in (Phase.IDLE, Phase.STOPPING))

    def begin_capture(self):
        with self.lock:
            ticket = self.ticket()
            if not self.current(ticket) or not self.enabled.is_set():
                return None
            self.capture_inflight += 1
            self.captures += 1
            return ticket

    def finish_capture(self):
        with self.lock:
            self.capture_inflight -= 1

    def begin_inference(self, ticket):
        with self.lock:
            if not self.current(ticket) or self.phase == Phase.RECOVERY or self.kind in ("anchor", "reference", "equipment", "pitch"):
                return False
            self.inference_inflight += 1
            self.predictions += 1
            return True

    def finish_inference(self):
        with self.lock:
            self.inference_inflight -= 1

    def fresh(self, scene, now=None):
        now = perf_counter() if now is None else now
        with self.lock:
            return bool(scene and scene.frame is not None and scene.hwnd and scene.anchor_valid
                        and scene.generation == self.generation and scene.captured >= self.born
                        and 0 <= now - scene.captured < .15 and not scene.inference_pending
                        and (self.kind != "hunt" or scene.hazards_checked))

    def activate(self, scene):
        with self.lock:
            if (self.phase == Phase.RECOVERY or self.kind not in ("hunt", "sensitivity")
                    or (self.recovery_blocks_idle and not self.recovery_loadout_ready) or not self.fresh(scene)):
                return False
            if self.resume_geometry and self.resume_geometry != (scene.hwnd, scene.frame.size):
                return False
            self.control_active = True
            if self.kind == "hunt":
                self.phase = Phase.HUNT
                self.recovery_blocks_idle = False
                self.resume_geometry = None
            return True

    def permits(self, generation, mode, *, include_paused=False):
        with self.lock:
            expected = "hunt" if mode == "track" else "sensitivity" if mode == "calibrate" else None
            return bool(self.control_active and generation == self.generation and self.kind == expected
                        and (include_paused or mode != "track" or not self.hunt_input_paused)
                        and self.phase not in (Phase.IDLE, Phase.STOPPING))

    def pause_hunt_input(self, ticket, paused):
        with self.lock:
            if not self.current(ticket) or ticket.kind != "hunt" or self.phase != Phase.HUNT:
                return
            if paused and not self.hunt_input_paused:
                self.released = False
                self.hunt_input_paused = True
            elif not paused and self.released:
                self.hunt_input_paused = False

    def begin_recovery(self, ticket):
        with self.lock:
            if not self.current(ticket) or self.phase != Phase.HUNT or not self.control_active:
                return False
            self._enter_recovery("사망 감지 · 자동 사냥 일시정지")
            return True

    def _enter_recovery(self, reason):
        self.phase = Phase.RECOVERY
        self.recovery_loadout_ready = False
        self.control_active = False
        self.released = False
        self.hunt_input_paused = False
        self.recovery_blocks_idle = True
        self.recovery_active = True
        self.reason = reason
        self.enabled.set()

    def request_forced_recovery(self):
        with self.lock:
            if self.phase in (Phase.IDLE, Phase.EQUIPMENT):
                self.generation += 1
                self.kind, self.born = "recovery", perf_counter()
            elif self.phase != Phase.HUNT or not self.control_active:
                return None
            self._enter_recovery("강제 사망 복구 테스트 · Roblox 화면 대기")
            return self.ticket()

    def complete_standalone_recovery(self, ticket):
        with self.lock:
            if not self.recovery_current(ticket) or self.kind != "recovery" or not self.released:
                return False
            self.stop("강제 사망 복구 테스트 완료 · 자동 사냥 정지 상태 유지")
            self.recovery_blocks_idle = False
            return True

    def recovery_current(self, ticket):
        with self.lock:
            return self.current(ticket) and self.phase == Phase.RECOVERY

    def resume_hunt(self, ticket, geometry):
        with self.lock:
            if not self.recovery_current(ticket) or self.kind != "hunt" or not self.released:
                return None
            self.generation += 1
            self.born = perf_counter()
            self.phase = Phase.PREPARING
            self.resume_geometry = geometry
            self.recovery_loadout_ready = True
            self.reason = "재장착 확인 완료 · 새 사냥 화면 대기"
            return self.ticket()

    def finish_recovery(self):
        with self.lock:
            self.recovery_active = False
            if self.phase == Phase.STOPPING:
                self.recovery_blocks_idle = False

    def stop(self, reason):
        with self.lock:
            if self.phase == Phase.IDLE:
                self.reason = reason
                return self.generation
            if self.phase != Phase.STOPPING:
                self.generation += 1
                self.released = False
            self.kind = None
            self.control_active = False
            self.hunt_input_paused = False
            self.phase = Phase.STOPPING
            self.reason = reason
            self.enabled.clear()
            return self.generation

    def acknowledge_release(self):
        with self.lock:
            self.released = True

    def settle(self):
        with self.lock:
            if (self.phase == Phase.STOPPING and self.released and not self.recovery_active
                    and not self.capture_inflight and not self.inference_inflight):
                self.phase = Phase.IDLE
                return True
            return self.phase == Phase.IDLE


class SessionInput:
    """Serialize positive input with cancellation; releases and independent idle jump remain allowed."""
    def __init__(self, backend, runtime):
        object.__setattr__(self, "backend", backend)
        object.__setattr__(self, "runtime", runtime)
        object.__setattr__(self, "generation", 0)
        object.__setattr__(self, "mode", None)

    def __getattr__(self, name):
        return getattr(self.backend, name)

    def __setattr__(self, name, value):
        if name in {"generation", "mode"}:
            object.__setattr__(self, name, value)
        else:
            setattr(self.backend, name, value)

    def key(self, hwnd, key, down):
        with self.runtime.lock:
            idle = key == "Space" and not (self.runtime.recovery_blocks_idle or self.runtime.hunt_input_paused
                                           or self.runtime.phase in (Phase.PREPARING, Phase.STOPPING))
            if not down or idle or (self.mode == "track" and self.runtime.permits(self.generation, self.mode)):
                return self.backend.key(hwnd, key, down)

    def left_button(self, hwnd, button, down):
        with self.runtime.lock:
            if not down or (self.mode == "track" and self.runtime.permits(self.generation, self.mode)):
                return self.backend.left_button(hwnd, button, down)

    def yaw(self, hwnd, counts):
        with self.runtime.lock:
            if self.runtime.permits(self.generation, self.mode):
                return self.backend.yaw(hwnd, counts)

    def popup_move(self, hwnd, point, size):
        with self.runtime.lock:
            if self.mode == "track" and self.runtime.permits(self.generation, self.mode):
                return self.backend.popup_move(hwnd, point, size)
