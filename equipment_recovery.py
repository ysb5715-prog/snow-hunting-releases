"""Bounded, exclusive inventory recovery using the latest Roblox client frames."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from math import dist
from time import perf_counter

from inventory_detection import center, empty, fixed_signature, recovery_inventory, same_fixed_item
from weapon_detection import FULL_HOTBAR, TRAP_HOTBAR, SlotLocator


MAX_DRAG_ATTEMPTS = 3
DROP_SETTLE = .09
VIEW_PAUSE_LIMIT = 12.
TOTAL_VIEW_PAUSE = 30.
MAX_VIEW_RESTARTS = 8


class RecoveryError(RuntimeError):
    pass


class RecoveryTimeout(RecoveryError):
    pass


class PitchRecoveryError(RecoveryError):
    pass


class ShiftLockRecoveryError(RecoveryError):
    pass


class RecoveryInterrupted(RecoveryError):
    pass


class RecoveryCancelled(Exception):
    pass


@dataclass(frozen=True)
class InventoryFrame:
    raw: object
    state: str
    layout: object
    boxes: dict

    @property
    def open_grid(self):
        return self.state == "open" and self.layout is not None and self.boxes.keys() == set(FULL_HOTBAR)

    def crop(self, number):
        return self.raw.frame.crop(self.boxes[number])

    def occupied(self, numbers):
        return frozenset(number for number in numbers if not empty(self.crop(number)))


class EquipmentRecovery:
    def __init__(self, runtime, inputs, source, matcher, closing, report, pitch_settings=None):
        self.runtime, self.io, self.source = runtime, inputs, source
        self.matcher, self.closing, self.report = matcher, closing, report
        self.pitch_settings = pitch_settings
        self.held = []
        self._observed_raw = self._observed_frame = None
        self.confirmed_locator = SlotLocator()
        self.center_locator = SlotLocator()

    def active(self):
        if self.closing.is_set() or not self.runtime.recovery_current(self.ticket):
            raise RecoveryCancelled()
        if not self.io.focused(self.hwnd):
            raise RecoveryError("Roblox 창 포커스 상실")

    def raw_frame(self):
        raw = self.source()
        if raw and raw.frame is not None and raw.generation == self.ticket.generation:
            if raw.hwnd != self.hwnd or raw.frame.size != self.size:
                raise RecoveryError("복구 중 Roblox 창 또는 클라이언트 크기 변경")
            if raw.capture_status == "연결됨" and 0 <= perf_counter()-raw.captured < .20:
                return raw
        return None

    def observe(self, raw):
        if raw is self._observed_raw:
            return self._observed_frame
        self._observed_raw, self._observed_frame = raw, None
        # Keep the last validated row across occlusion. The regular locator
        # drops its cache on a black frame and a nearly empty row can be hard
        # to rediscover from contours in the restored screen.
        confirmed = self.confirmed_locator
        key = raw.hwnd, raw.frame.size
        if confirmed.key == key and confirmed.valid(raw.frame) and all(confirmed.visibility):
            self._observed_frame = self.inventory_frame(raw, confirmed.slots)
            if self._observed_frame:
                return self._observed_frame
        locator = self.matcher.locator
        slots = locator.inspect(raw.frame, raw.hwnd)
        if (not slots or not all(locator.visibility)) and raw.frame.width >= 1200:
            # In wide clients, unrelated HUD contours can outrank the actual
            # row. Search a centered crop using the same 9/10-slot validator.
            inset = round(raw.frame.width*.23)
            middle = raw.frame.crop((inset, 0, raw.frame.width-inset, raw.frame.height))
            locator = self.center_locator
            slots = locator.inspect(middle, key)
            slots = tuple(replace(slot, box=(x+inset, y, r+inset, b))
                          for slot in slots for x, y, r, b in (slot.box,))
        if slots and locator.cached and all(locator.visibility):
            self._observed_frame = self.inventory_frame(raw, slots)
        return self._observed_frame

    def inventory_frame(self, raw, slots):
        state, layout, slots = recovery_inventory(raw.frame, slots)
        if state == "uncertain":
            return None
        self.confirmed_locator.key = raw.hwnd, raw.frame.size
        self.confirmed_locator.slots = slots
        return InventoryFrame(raw, state, layout, {slot.number: slot.box for slot in slots})

    def view(self):
        raw = self.raw_frame()
        frame = self.observe(raw) if raw else None
        return frame if frame and (frame.open_grid or frame.state == "closed") else None

    def wait(self, predicate, reason, *, after=0., timeout=2., stable=2, identity=bool, stable_for=0.,
             inventory=False, interrupt_on_hidden=False):
        deadline, paused, closed_since = perf_counter()+timeout, None, None
        last, streak, previous = after, 0, None
        started = after
        while True:
            self.active()
            now = perf_counter()
            frame = self.view()
            if frame and inventory and not frame.open_grid:
                closed_since = now if closed_since is None else closed_since
                if now-closed_since >= .25:
                    raise RecoveryInterrupted("인벤토리가 닫혀 현재 슬롯을 다시 확인합니다")
                frame = None
            else:
                closed_since = None
            if not frame:
                if self.held or interrupt_on_hidden:
                    raise RecoveryInterrupted("입력 중 Roblox 화면 또는 무기창 가림")
                if paused is None:
                    paused, streak, previous = now, 0, None
                    self.report("Roblox 화면 복귀 대기 중")
                if now-paused >= VIEW_PAUSE_LIMIT or self.view_pause+now-paused >= TOTAL_VIEW_PAUSE:
                    raise RecoveryError("Roblox 화면 또는 하단 슬롯 복귀 시간 초과")
            elif paused is not None:
                self.view_pause += now-paused
                deadline += now-paused
                paused = None
                self.report("Roblox 화면 복귀 · 현재 장착 상태 확인 중")
            if frame and now >= deadline:
                raise RecoveryTimeout(reason)
            if frame and frame.raw.captured > last:
                gap = frame.raw.captured-last
                last = frame.raw.captured
                result = predicate(frame)
                state = identity(result) if result else None
                if state is None or state != previous or (stable_for and gap >= .20):
                    started, streak = last, 0
                streak += int(state is not None)
                previous = state
                if (streak >= stable and last-started >= stable_for
                        and perf_counter()-last < .20 and self.raw_frame()):
                    return result
            self.closing.wait(.035)

    def sleep(self, seconds):
        end = perf_counter()+seconds
        while perf_counter() < end:
            self.active()
            self.closing.wait(min(.035, max(0., end-perf_counter())))

    def send(self, operation, *args, inventory=False):
        with self.runtime.lock:
            self.active()
            if not self.runtime.released:
                raise RecoveryError("입력 직전 기존 키 해제 상태 확인 실패")
            frame = self.view()
            if not frame or (inventory and not frame.open_grid):
                raise RecoveryInterrupted("입력 직전 Roblox 화면 또는 무기창 가림")
            operation(self.hwnd, *args)

    @contextmanager
    def hold(self, operation, key, *, inventory=False):
        self.send(operation, key, True, inventory=inventory)
        entry = (operation, key)
        self.held.append(entry)
        try:
            yield
        finally:
            operation(self.hwnd, key, False)
            self.held.remove(entry)

    def key(self, key, hold=.04, *, inventory=False):
        with self.hold(self.io.key, key, inventory=inventory):
            self.sleep(hold)

    def near(self, point):
        cursor = self.io.client_cursor(self.hwnd)
        return cursor is not None and dist(cursor, point) <= 3

    def centered(self, point):
        return point is not None and dist(point, tuple(value/2 for value in self.size)) <= max(6., min(self.size)*.01)

    def move(self, point):
        self.send(self.io.popup_move, point, self.size, inventory=True)

    def current_inventory(self):
        self.active()
        frame = self.view()
        if not frame or not frame.open_grid:
            raise RecoveryInterrupted("입력 직전 열린 인벤토리의 하단 10슬롯 가림")
        return frame

    def click(self, point, count=1, guard=None):
        frame = self.current_inventory()
        x, y, r, b = frame.layout.panel
        px, py = point
        if not (x < px < r and y < py < b):
            raise RecoveryError("클릭 좌표가 인벤토리 영역을 벗어남")
        step = max(2, round(frame.layout.side*.07))
        self.move((max(x+1, px-step), min(b-1, py+step)))
        self.sleep(.065)
        self.move(point)
        self.sleep(.085)
        for i in range(count):
            fresh = self.current_inventory()
            x, y, r, b = fresh.layout.panel
            if not (x < point[0] < r and y < point[1] < b):
                raise RecoveryError("클릭 좌표가 인벤토리 영역을 벗어남")
            if guard and not guard(fresh):
                return
            if not self.near(point):
                raise RecoveryTimeout("클릭 전 마우스 커서 위치 불일치")
            with self.hold(self.io.left_button, "left", inventory=True):
                self.sleep(.07)
            if i+1 < count:
                self.sleep(.075)

    def clear_search(self, frame):
        for attempt in range(3):
            if not frame.layout.has_query(frame.raw.frame):
                return frame
            try:
                self.click(frame.layout.clear_point)
                return self.wait(lambda fresh: fresh if not fresh.layout.has_query(fresh.raw.frame) else None,
                                 "인벤토리 검색어 초기화 실패", after=perf_counter(), timeout=.65, inventory=True)
            except RecoveryTimeout:
                if attempt == 2:
                    raise
                frame = self.current_inventory()

    def open_inventory(self):
        get_open = lambda frame: frame if frame.open_grid else None
        frame = self.wait(lambda fresh: fresh if fresh.state == "closed" or fresh.open_grid else None,
                          "인벤토리 및 하단 슬롯 상태 확인 실패", timeout=2.5)
        for attempt in range(2):
            if frame.open_grid:
                break
            self.key("Backtick")
            try:
                frame = self.wait(get_open, "백틱 입력 후 열린 인벤토리의 하단 10슬롯 확인 실패",
                                  after=perf_counter())
            except RecoveryTimeout:
                if attempt:
                    raise
                frame = self.wait(lambda fresh: fresh, "인벤토리 열림 여부 재확인 실패")
        for attempt in range(2):
            point = frame.layout.park_point
            self.move(point)
            try:
                return self.wait(lambda fresh: get_open(fresh) if self.near(point) else None,
                                 "인벤토리에서 마우스 커서 조작 불가", after=perf_counter(), timeout=.5,
                                 inventory=True)
            except RecoveryTimeout:
                if attempt or not (self.io.cursor_confined() or self.centered(self.io.client_cursor(self.hwnd))):
                    raise
                self.key("Shift", .18, inventory=True)
                frame = self.wait(get_open, "시프트락 전환 후 인벤토리 확인 실패", after=perf_counter(),
                                  inventory=True)

    def inventory_step(self, step):
        while True:
            try:
                return step(self.open_inventory())
            except RecoveryInterrupted as exc:
                self.view_restarts += 1
                if self.view_restarts > MAX_VIEW_RESTARTS:
                    raise RecoveryError("Roblox 화면 전환이 반복되어 복구가 중단됨") from exc
                self.report(f"{exc} · 현재 장착 상태에서 복구 재개")

    @staticmethod
    def removal_inventory(frame):
        return frame.open_grid and not frame.layout.has_query(frame.raw.frame)

    def drag(self, frame, number, retry):
        if number not in self.setup.slots or not self.removal_inventory(frame):
            raise RecoveryError("해제 대상 슬롯 또는 인벤토리 보관 영역 확인 실패")
        slot = center(frame.boxes[number])
        x, y = slot
        side = frame.layout.side
        target = frame.layout.storage_point(x, retry)
        origin_x = x+round((-.13 if retry else .13)*side)
        origin = origin_x, y+round(.21*side)

        # Approach and start moving while the button is still over the source slot.
        self.move((origin_x, y+round(.34*side)))
        self.sleep(.055)
        self.move(origin)
        self.wait(lambda fresh: self.removal_inventory(fresh) and self.near(origin)
                  and dist(center(fresh.boxes[number]), slot) <= 3,
                  f"{number}번 슬롯의 마우스 위치 확인 실패",
                  after=perf_counter()+.065, timeout=.45, stable=1, inventory=True)

        with self.hold(self.io.left_button, "left", inventory=True):
            self.sleep(.11 if retry else .075)
            for offset in (.09, -.05, -.21, -.38):
                self.move((origin_x, y+round(offset*side)))
                self.sleep(.048)
            lift = origin_x, y-round(.38*side)
            for part in (.30, .62, 1.):
                self.move(tuple(round(start+part*(end-start)) for start, end in zip(lift, target)))
                self.sleep(.037)

            self.wait(lambda fresh: self.removal_inventory(fresh) and self.near(target)
                      and dist(fresh.layout.storage_point(center(fresh.boxes[number])[0], retry), target) <= 3,
                      "인벤토리 보관 영역으로 드래그 실패",
                      after=perf_counter()+.035, timeout=.55, inventory=True)

        released = perf_counter()
        self.sleep(.065)
        self.move(frame.layout.park_point)
        return released

    def settled_hotbar(self, after):
        def snapshot(fresh):
            if self.removal_inventory(fresh):
                return fresh, fresh.occupied(self.setup.slots)

        return self.wait(snapshot, "사용 대상 슬롯 상태 확인 실패", after=after, stable=3,
                         stable_for=.14, identity=lambda result: (result[0].boxes, result[1]), inventory=True)

    def remove_items(self, frame, attempts):
        if not self.removal_inventory(frame):
            raise RecoveryError("아이템 해제 전 열린 인벤토리의 하단 10슬롯 확인 실패")
        frame, occupied = self.settled_hotbar(after=frame.raw.captured)
        while True:
            if not self.verify_fixed(frame):
                raise RecoveryError("아이템 해제 전 1·2번 고정 슬롯을 확인할 수 없습니다.")
            if not occupied:
                return frame
            number = next(number for number in self.setup.slots if number in occupied)
            attempt = attempts[number]
            if attempt >= MAX_DRAG_ATTEMPTS:
                raise RecoveryError(f"{number}번 슬롯 해제 실패 ({attempt}회 시도)")
            attempts[number] += 1
            self.report(f"기존 아이템 해제 중 · {number}번 슬롯 ({attempt+1}/{MAX_DRAG_ATTEMPTS}회)")
            try:
                released = self.drag(frame, number, retry=attempt > 0)
                frame = self.wait(lambda fresh: fresh if self.removal_inventory(fresh)
                                  and empty(fresh.crop(number)) else None,
                                  f"{number}번 슬롯 해제 확인 시간 초과",
                                  after=released+DROP_SETTLE, timeout=1.35, stable=3, stable_for=.11,
                                  identity=lambda fresh: fresh.boxes[number], inventory=True)
            except RecoveryInterrupted:
                attempts[number] -= 1
                raise
            except RecoveryTimeout as exc:
                self.report(f"{number}번 슬롯 해제 재확인 중 · {exc}")
                self.move(frame.layout.park_point)
                frame, occupied = self.settled_hotbar(after=perf_counter()+DROP_SETTLE)
                continue

            occupied = frame.occupied(self.setup.slots)
            if not occupied:
                # Confirm the entire row again before allowing the first search.
                frame, occupied = self.settled_hotbar(after=frame.raw.captured)
    def matching_result(self, frame, weapon):
        if not frame.open_grid or not frame.layout.has_query(frame.raw.frame):
            return None
        boxes = frame.layout.results(frame.raw.frame)
        crops = {box: frame.raw.frame.crop(box) for box in boxes}
        scores = self.matcher.coarse_scores(crops, (weapon.identifier,))[weapon.identifier]
        if not scores or max(scores.values()) < self.setup.threshold:
            scores = self.matcher.native_scores(weapon.identifier, crops)
        ranked = sorted(((score, box) for box, score in scores.items()), reverse=True)
        if not ranked or ranked[0][0] < self.setup.threshold:
            return None
        # Several nearby candidate rectangles can describe the same tile.
        score, box = ranked[0]
        for runner_up, other in ranked[1:]:
            if dist(center(box), center(other)) > frame.layout.side*.75 and score-runner_up < .05:
                return None
        alternatives = {"Dual.png": "Ice Blade.png", "Ice Blade.png": "Dual.png"}
        alternative = alternatives.get(weapon.identifier)
        if alternative and alternative in self.matcher.templates:
            other_score = self.matcher.coarse_scores({box: crops[box]}, (alternative,))[alternative].get(box, -1.)
            if other_score >= score-.05:
                return None
        return frame, box

    def search_result(self, frame, weapon, index):
        self.report(f"무기 검색 중 · {weapon.name} ({index}/{self.equip_target})")
        frame = self.clear_search(frame)
        self.click(frame.layout.search_point)
        self.sleep(.04)
        self.current_inventory()
        if self.io.modifier_active():
            raise RecoveryError("사용자 Shift/Ctrl/Alt 입력 상태에서 검색어 붙여넣기 불가")
        with self.io.clipboard_text(weapon.search_name) as require_current:
            with self.hold(self.io.key, "Ctrl", inventory=True):
                self.key("A", inventory=True)
                require_current()
                self.key("V", inventory=True)
            # Roblox can read the clipboard after the key event reaches its UI.
            return self.wait(lambda fresh: self.matching_result(fresh, weapon),
                             f"{weapon.name} 붙여넣기 후 검색 결과 없음 또는 무기 식별 실패",
                             after=perf_counter()+.12, timeout=1.25, identity=lambda result: result[1],
                             inventory=True, interrupt_on_hidden=True)

    def equip(self, frame, weapon, equipped, index):
        def reconcile(fresh):
            if not self.verify_fixed(fresh):
                return None
            if self.verify_weapons(fresh, equipped) is not None:
                return fresh, True
            if self.verify_weapons(fresh, equipped[:-1]) is not None:
                return fresh, False

        for attempt in range(3):
            frame, done = self.wait(reconcile, f"{weapon.name} 재시도 전 예상과 다른 아이템 확인 또는 장착 상태 확인 실패",
                                    after=frame.raw.captured, inventory=True, stable=3, stable_for=.11,
                                    identity=lambda value: (value[1], value[0].occupied(self.setup.slots)))
            if done:
                self.report(f"{weapon.name} 장착 완료 ({index}/{self.equip_target})")
                return frame
            previous = frame.occupied(self.setup.slots)
            try:
                # Re-read the search result on every attempt. A partially processed
                # double click can reshuffle the visible items before a retry.
                frame, box = self.search_result(frame, weapon, index)
                self.report(f"무기 장착 중 · {weapon.name} ({attempt+1}/3회)")

                def same_result(fresh):
                    if fresh.occupied(self.setup.slots) != previous or not self.verify_fixed(fresh):
                        return False
                    result = self.matching_result(fresh, weapon)
                    return result is not None and result[1] == box

                self.click(center(box), 2, guard=same_result)
                self.move(frame.layout.park_point)

                def verified(fresh):
                    if self.verify_fixed(fresh) and self.verify_weapons(fresh, equipped) is not None:
                        return fresh

                frame = self.wait(verified, f"{weapon.name} 더블클릭 후 장착 확인 실패",
                                  after=perf_counter()+.08, timeout=1.45, stable=3, stable_for=.11, inventory=True)
                self.report(f"{weapon.name} 장착 완료 ({index}/{self.equip_target})")
                return frame
            except RecoveryTimeout as exc:
                if attempt == 2:
                    raise
                self.report(f"{weapon.name} 장착 상태 재확인 · {exc}")
                frame = self.wait(lambda fresh: fresh, "재장착 중 인벤토리 확인 실패", inventory=True)

    def verify_weapons(self, frame, names):
        occupied = frame.occupied(self.setup.slots) if frame.open_grid else self.setup.slots
        if frame.open_grid and len(occupied) != len(names):
            return None
        matches = self.matcher.match({number: frame.crop(number) for number in occupied}, names, self.setup.threshold)
        return matches if all(match.present is True for match in matches) else None

    def verify_fixed(self, frame):
        for number, signature in self.fixed.items():
            if number not in frame.boxes:
                # Slot 2 was checked while visible in the open grid.
                if frame.state == "closed" and number == 2 and frame.boxes.keys() == set(TRAP_HOTBAR):
                    continue
                return False
            crop = frame.crop(number)
            unchanged = empty(crop) if signature is None else same_fixed_item(signature, fixed_signature(crop))
            if not unchanged:
                return False
        return True

    def verify_final(self, frame, state):
        if frame.state != state or (state == "open" and not frame.open_grid) or not self.verify_fixed(frame):
            return None
        return self.verify_weapons(frame, self.expected)

    def close_inventory(self, frame, restore_shiftlock):
        frame = self.clear_search(frame)
        self.move(frame.layout.park_point)
        self.sleep(.05)
        before = self.io.client_cursor(self.hwnd)
        for attempt in range(2):
            self.key("Backtick", inventory=True)
            try:
                self.wait(lambda fresh: fresh.state == "closed", "인벤토리 닫기 실패", after=perf_counter())
                break
            except RecoveryTimeout:
                if attempt:
                    raise
                if self.wait(lambda fresh: fresh, "인벤토리 닫힘 여부 재확인 실패").state == "closed":
                    break
        if not restore_shiftlock:
            return

        def locked(fresh):
            cursor = self.io.client_cursor(self.hwnd)
            return (fresh.state == "closed" and self.centered(cursor)
                    and (self.io.cursor_confined() or (before is not None and not self.centered(before))))

        for attempt in range(3):
            try:
                self.wait(locked, "사냥용 시프트락 복원 실패", timeout=.45, stable=3)
                return
            except RecoveryTimeout as exc:
                if attempt == 2:
                    raise ShiftLockRecoveryError(str(exc)) from exc
                self.key("Shift", .18)

    def confirm_closed(self):
        return self.wait(lambda fresh: self.verify_final(fresh, "closed"),
                         "인벤토리 닫힘 후 무기 또는 고정 슬롯 검증 실패", stable=3, stable_for=.10)

    def restore_pitch(self):
        calibration = self.pitch_settings()
        if calibration is None:
            self.report("부활 피치 미설정 · 수직 입력 생략")
            return
        if not calibration.counts:
            self.report("부활 피치 적용 완료 · 0 counts")
            return

        def locked():
            return self.io.cursor_confined() and self.centered(self.io.client_cursor(self.hwnd))

        try:
            deadline = perf_counter()+.65
            while not locked() and perf_counter() < deadline:
                self.sleep(.035)
            self.report(f"부활 피치 적용 중 · {calibration.counts:+d} counts")
            for counts in calibration.steps():
                with self.runtime.lock:
                    self.active()
                    if not self.runtime.released or not locked():
                        raise PitchRecoveryError("수직 입력 전 기존 입력 해제 또는 시프트락을 확인할 수 없습니다.")
                    self.io.pitch(self.hwnd, counts)
                self.sleep(.016)
        except (RecoveryError, OSError) as exc:
            raise PitchRecoveryError(str(exc)) from exc
        self.report(f"부활 피치 적용 완료 · {calibration.counts:+d} counts")

    def run(self, ticket, raw, setup, *, forced=False):
        self.ticket, self.hwnd, self.size, self.setup = ticket, raw.hwnd, raw.frame.size, setup
        self.view_restarts, self.view_pause = 0, 0.
        self._observed_raw = self._observed_frame = None
        self.confirmed_locator.key = None
        try:
            if hasattr(self.io, "prepare_thread"):
                self.io.prepare_thread()
            names = setup.selected
            if not names:
                raise RecoveryError("사망 후 재장착할 추가 무기가 없습니다.")
            if not forced:
                self.report("부활 대기 중")
                self.sleep(setup.respawn_seconds)
            end = perf_counter()+1.5
            while not self.runtime.released and perf_counter() < end:
                self.sleep(.025)
            if not self.runtime.released:
                raise RecoveryError("기존 사냥 입력 해제 시간 초과")
            if self.io.modifier_active():
                raise RecoveryError("사용자 Shift/Ctrl/Alt 입력 상태에서 복구 시작 불가")
            restore_shiftlock = ticket.kind == "hunt" or self.io.cursor_confined()
            self.report("인벤토리 열기")
            frame = self.inventory_step(self.clear_search)
            fixed = {number: frame.crop(number) for number in (1, 2)}
            self.fixed = {number: None if empty(crop) else fixed_signature(crop) for number, crop in fixed.items()}
            weapons = [self.matcher.weapons.get(name) for name in names]
            if not all(weapon and weapon.search_name for weapon in weapons):
                raise RecoveryError("사용 무기의 템플릿 또는 검색어 누락")
            attempts = dict.fromkeys(setup.slots, 0)
            self.inventory_step(lambda fresh: self.remove_items(self.clear_search(fresh), attempts))
            self.expected = names
            self.equip_target = len(weapons)
            for i, weapon in enumerate(weapons, 1):
                self.inventory_step(lambda fresh: self.equip(fresh, weapon, names[:i], i))
            self.report(f"장착 검증 중 · 무기 {len(self.expected)}개")

            def close_verified(fresh):
                frame = self.wait(lambda current: current if self.verify_final(current, "open") else None,
                                  "인벤토리의 무기 또는 고정 슬롯 검증 실패", after=fresh.raw.captured, inventory=True)
                self.close_inventory(frame, restore_shiftlock)

            self.inventory_step(close_verified)
            verified = self.confirm_closed()
            if self.pitch_settings and ticket.kind == "hunt" and not forced:
                self.restore_pitch()
            return verified
        finally:
            cleanup_error = None
            for operation, key in reversed(self.held[:]):
                for attempt in range(3):
                    try:
                        operation(self.hwnd, key, False)
                        self.held.remove((operation, key))
                        break
                    except OSError as exc:
                        if attempt == 2:
                            cleanup_error = exc
                        self.closing.wait(.025)
            if cleanup_error:
                raise RecoveryError(f"복구 입력 해제 실패 · {cleanup_error}") from cleanup_error
