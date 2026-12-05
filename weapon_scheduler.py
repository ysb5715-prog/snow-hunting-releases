"""독립 쿨타임을 지키는 직렬 무기 공격 스케줄러. 외부 패키지가 필요 없습니다."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import time
from typing import Callable


SLOTS = (1, 3, 4, 5, 6, 7, 8, 9, 0)
DEFAULT_COOLDOWN_MS = 750.0
SWAP_ONLY_KEY_HOLD_MS = 5.0
SWAP_ONLY_MIN_INTERVAL_MS = SWAP_ONLY_KEY_HOLD_MS + 1.0
SWAP_ONLY_MAX_INTERVAL_MS = 600000.0


def validate_swap_only_interval(value: float) -> float:
    if type(value) not in (int, float) or not SWAP_ONLY_MIN_INTERVAL_MS <= value <= SWAP_ONLY_MAX_INTERVAL_MS:
        raise ValueError(f"순환 쿨타임은 {SWAP_ONLY_MIN_INTERVAL_MS:g}~{SWAP_ONLY_MAX_INTERVAL_MS:g}ms로 입력해 주세요.")
    return float(value)


def swap_only_step_ms(cycle_ms: float, count: int) -> float:
    """Keep enough time to hold and release each slot key."""
    return validate_swap_only_interval(cycle_ms) / count


@dataclass(frozen=True)
class AttackSettings:
    count: int = 4
    cooldown_ms: float = DEFAULT_COOLDOWN_MS
    equip_ms: float = 15.0
    click_hold_ms: float = 10.0
    key_hold_ms: float = 5.0
    extra_gap_ms: float = 0.0

    def __post_init__(self):
        if type(self.count) is not int or not 1 <= self.count <= len(SLOTS):
            raise ValueError("무기 개수는 1~9개로 선택해 주세요.")
        for name in ("cooldown_ms", "equip_ms", "click_hold_ms", "key_hold_ms", "extra_gap_ms"):
            value = getattr(self, name)
            if type(value) not in (int,float) or not math.isfinite(value) or value < 0 or value > 600000:
                raise ValueError("시간은 0~600000ms 사이의 유한한 숫자로 입력해 주세요.")
        if self.cooldown_ms < 1:
            raise ValueError("쿨타임은 1ms 이상으로 입력해 주세요.")

    @property
    def slots(self):
        return SLOTS[:self.count]

    @property
    def target_interval(self):
        # 화면 표시용 반올림 값은 스케줄러에 다시 넣지 않습니다.
        return self.cooldown_ms / (1000.0 * self.count)

    @property
    def configured_floor(self):
        switch_ms = self.key_hold_ms + self.equip_ms if self.count > 1 else 0.0
        return (switch_ms + self.click_hold_ms) / 1000.0

    @property
    def interval(self):
        return max(self.target_interval + self.extra_gap_ms / 1000.0,
                   self.configured_floor)


def automatic_settings(count: int, cooldown_ms: float = DEFAULT_COOLDOWN_MS) -> AttackSettings:
    """실제 게임 성공을 추정하지 않는 개수/목표 간격별 기본 입력 시간입니다."""
    base = AttackSettings(count=count,cooldown_ms=cooldown_ms)
    interval_ms = base.target_interval * 1000.0
    def clamp(value,low,high):
        return min(high,max(low,value))
    return AttackSettings(count=count,cooldown_ms=cooldown_ms,
        equip_ms=clamp(interval_ms*.20,15.0,40.0),
        key_hold_ms=clamp(interval_ms*.05,4.0,8.0),
        click_hold_ms=clamp(interval_ms*.08,8.0,12.0),
        extra_gap_ms=0.0)


@dataclass
class AttackProgress:
    next_index: int = 0
    attacks: int = 0
    previous_down: float | None = None


class WeaponScheduler:
    def __init__(self, *, clock=None, sleep=None):
        self.clock = clock or time.perf_counter
        self.sleep = sleep or time.sleep
        # 실제 입력 완료 시각을 보존해 빠른 일시정지/재시작에도 쿨타임을 지킵니다.
        self.last_attack: dict[int, float] = {}

    def wait_until(self, deadline: float, active: Callable[[], bool]) -> bool:
        while active():
            remaining = deadline - self.clock()
            if remaining <= 0:
                return active()
            # 긴 대기는 잘게 나누고 마지막 1ms도 sleep합니다. 바쁜 반복 대기가 없습니다.
            delay = min(0.010, remaining - 0.001) if remaining > 0.003 else min(0.001, remaining)
            self.sleep(delay)
        return False

    def run_swap_only(self, count: int, keyboard, active: Callable[[], bool], on_switch=None,
                      *, cooldown_ms=DEFAULT_COOLDOWN_MS, progress=None):
        """Schedule a rotation from one clock origin, without replaying missed presses."""
        slots = AttackSettings(count=count).slots
        period = swap_only_step_ms(cooldown_ms, count) / 1000.
        cooldown = cooldown_ms / 1000.
        hold = min(SWAP_ONLY_KEY_HOLD_MS / 1000., period / 2)
        progress = AttackProgress() if progress is None else progress
        index = progress.next_index % count
        previous = progress.previous_down
        anchor = max(self.clock(), previous + period) if previous is not None else self.clock()
        prior_rotation = self.last_attack.copy()
        tick = 0
        while active():
            slot = slots[index]
            previous = progress.previous_down
            last_slot = self.last_attack.get(slot)
            nominal = anchor + tick * period
            due = max(nominal, prior_rotation.get(slot, -math.inf) + cooldown)
            if not self.wait_until(due, active):
                return
            # Small timer overshoots do not compound. Reschedule after a real
            # stall so that two presses cannot land in the same time window.
            if due > nominal or self.clock() - nominal >= period / 2:
                anchor, tick = self.clock(), 0
            key = str(slot)
            try:
                if keyboard.press(key) is False:
                    return
                began = self.clock()
                self.last_attack[slot] = progress.previous_down = began
                progress.next_index = (index + 1) % count
                progress.attacks += 1
                if on_switch is not None:
                    on_switch(dict(slot=slot, count=progress.attacks,
                                   gap_ms=None if previous is None else (began - previous) * 1000,
                                   slot_gap_ms=None if last_slot is None else (began - last_slot) * 1000))
                if not self.wait_until(began + hold, active):
                    return
            finally:
                keyboard.release(key)
            index = progress.next_index
            tick += 1

    def run(self, settings: AttackSettings, keyboard, mouse, button,
            active: Callable[[], bool], on_attack=None, *, progress=None,
            on_select=None, on_fire=None) -> None:
        cooldown = settings.cooldown_ms / 1000.0
        equip = settings.equip_ms / 1000.0
        key_hold = settings.key_hold_ms / 1000.0
        click_hold = settings.click_hold_ms / 1000.0
        slots = settings.slots
        period = settings.interval
        anchor = None
        tick = 0
        progress = progress if progress is not None else AttackProgress()
        slot_index = progress.next_index % len(slots)
        previous_down = progress.previous_down
        selected_once = False
        key_io = mouse_io = 0.0
        recent = deque(maxlen=50)
        while active():
            slot = slots[slot_index]
            switch = len(slots) > 1 or not selected_once
            nominal = self.clock() if anchor is None else anchor + tick * period
            last_slot_attack = self.last_attack.get(slot, -math.inf)
            cooldown_due = last_slot_attack + cooldown
            # 늦어진 클릭 직후에도 간격을 확보하여 밀린 공격을 몰아치지 않습니다.
            cadence_due = previous_down + period if previous_down is not None else -math.inf
            due = max(nominal, cooldown_due, cadence_due)
            lead = key_hold + equip + key_io if switch else 0.0
            if not self.wait_until(due - lead, active):
                return
            if switch:
                key = str(slot)  # 상단 숫자키만 사용합니다. 2번과 숫자패드는 쓰지 않습니다.
                if on_select is not None:
                    reason = "slot-cooldown" if due == cooldown_due else "attack-interval" if due == cadence_due else "rotation"
                    on_select(slot, reason, max(0., (cooldown_due - self.clock()) * 1000.))
                io = 0.0
                began = self.clock()
                try:
                    if keyboard.press(key) is False:
                        return
                    io += self.clock() - began
                    if not self.wait_until(self.clock() + key_hold, active):
                        return
                finally:
                    began_release = self.clock()
                    keyboard.release(key)
                    io += self.clock() - began_release
                key_io = io
                selected_once = True
                if not self.wait_until(self.clock() + equip, active):
                    return
            # 장착 대기나 다른 슬롯 입력 중에도 각 무기의 쿨타임은 흐릅니다.
            due = max(due, self.last_attack.get(slot, -math.inf) + cooldown)
            if not self.wait_until(due, active) or not active():
                return
            began = self.clock()
            try:
                try:
                    if mouse.press(button) is False:
                        return
                except Exception:
                    # 입력이 일부 전달됐을 가능성을 고려해 재시도도 쿨타임을 지킵니다.
                    self.last_attack[slot] = self.clock()
                    raise
                down = self.clock()  # 입력 완료 직후를 기록하여 쿨타임을 보수적으로 지킵니다.
                press_io = down - began
                self.last_attack[slot] = down
                recent.append(down)
                progress.attacks += 1
                progress.previous_down = down
                progress.next_index = (slot_index + 1) % len(slots)
                if on_fire is not None:
                    elapsed_ms = (down - last_slot_attack) * 1000. if math.isfinite(last_slot_attack) else None
                    on_fire(slot, progress.attacks, elapsed_ms)
                if not self.wait_until(down + click_hold, active):
                    return
            finally:
                began_release = self.clock()
                mouse.release(button)
                mouse_io = self.clock() - began_release
            mouse_io += press_io
            # 설정된 대기와 실측 입력 소요 시간을 모두 반영합니다. 입력은 항상 직렬입니다.
            io_floor = settings.configured_floor + mouse_io + (key_io if len(slots) > 1 else 0.0)
            next_period = max(settings.interval, io_floor)
            if anchor is None or not math.isclose(next_period, period, abs_tol=1e-9, rel_tol=1e-9):
                anchor, tick = down, 1
            else:
                tick += 1
            period = next_period
            previous_down = down
            if self.clock() >= anchor + tick * period:
                # 이미 놓친 시간대는 버리고 실제 클릭 시각을 기준으로 다시 맞춥니다.
                anchor, tick = down, 1
            if on_attack is not None:
                observed = None if len(recent) < 2 else (recent[-1] - recent[0]) / (len(recent) - 1)
                on_attack({"slot": slot, "count": progress.attacks, "at": down,
                           "target_ms": settings.target_interval * 1000.0,
                           "effective_ms": period * 1000.0,
                           "observed_ms": None if observed is None else observed * 1000.0})
            slot_index = progress.next_index
