"""UI lifecycle actions. Hunting geometry, inference settings and scheduling remain separate."""
from dataclasses import asdict, replace
from queue import Empty, Queue
from time import perf_counter
import tkinter as tk
from tkinter import messagebox, simpledialog

from PIL import ImageTk, Image
import beta_preferences as beta
from detection_pipeline import DetectionPacket
from entry_detection import EntryStatus
from ground_direction import ground
from image_transform import ImageTransform
from player_anchor import Anchor
from pitch_calibration import RespawnPitch
from pitch_recording import PitchRecording
from preview_theme import apply_theme
from preview_theme import palette
from runtime_session import Phase
from termination_alert import deliver, message as termination_message
from weapon_scheduler import AttackSettings, validate_swap_only_interval


class LifecycleActions:
    def select_page(self, key):
        if key == "detection":
            key = "targets"
            self.layout.target_tabs.select(1)
        if key != self.page and getattr(self, "_shortcut_capture", None) is not None:
            self.cancel_shortcut_capture()
        if key != self.page and self.runtime.kind in ("test", "anchor", "reference", "equipment", "pitch"):
            self.stop_tracking("설정 화면 전환 · 작업 정지")
        self.page = key
        self.layout.show_page(key)
        self.schedule_redraw()

    def refresh_summary(self):
        self.phase_text.set(self.runtime.phase.value)
        self.hotkey_text.set((self.bound_hotkey or self.preferences.hotkey) + " · 시작/정지")
        self.setup_text.set(("발밑 보정 완료" if self.anchor else "발밑 미보정") + "  ·  " +
                            (f"마우스 감도 {self.control.sensitivity:+.4f}°" if self.control.sensitivity else "마우스 감도 미보정")
                            + ("\n부활 피치 저장됨" if getattr(self, "respawn_pitch", None) else "\n부활 피치 미저장"))
        self.features_text.set(f"무기 스왑 {'사용' if self.weapon_swap.get() else '사용 안 함'} · {len(self.weapon_setup.attack_slots)}개"
                               f"    |    잠수 방지 {'사용' if self.idle_enabled.get() else '사용 안 함'}")
        stopping = self.runtime.phase == Phase.STOPPING
        recovering = self.runtime.phase == Phase.RECOVERY
        active = self.runtime.kind == "hunt" or recovering
        self.button.configure(text="정지 처리 중" if stopping else "복구 중지" if recovering else
                              "자동 사냥 정지" if active else "자동 사냥 시작",
                              style="Stop.TButton" if active else "Primary.TButton")
        self.button.state(["disabled"] if stopping or self._closing else ["!disabled"])
        self.test_button.configure(text="탐지 테스트 종료" if self.runtime.kind == "test" else "탐지 테스트 시작")
        self.preview_state.set("보정 화면 · 위치 선택" if self.click_mode else
                               "실시간 · " + self.runtime.phase.value if self.enabled.is_set() else "정지 · 마지막 화면")
        busy = self.runtime.kind == "hunt" or recovering
        for widget in (self.weapon_toggle, self.weapon_cooldown_field, self.weapon_cooldown_button):
            widget.state(["disabled"] if busy else ["!disabled"])
        self.equipment_panel.set_selection_enabled(not busy)

    def _clear_results(self):
        feed = self.feed_holder[0]
        if feed:
            feed.reset()
        self.latest_scene[0] = None
        self.capture_health[0] = None
        self.frame_metrics[0] = (None, None, None)
        self.entry_status[0] = EntryStatus()
        self.popup_pause.clear()
        while True:
            try:
                self.output.get_nowait()
            except Empty:
                break

    def _begin_mode(self, kind):
        self._clear_results()
        self.toggle_request.clear()
        ticket = self.runtime.request(kind)
        self.control_session = ticket.generation
        self._control_dispatched = False
        self._start_deadline = perf_counter() + 30
        self.click_mode = None
        self.target_text.set("현재 목표 —")
        self.status.set("모델 준비와 새 화면을 기다립니다." if kind in ("hunt", "sensitivity") else
                        "새 보정 화면을 캡처합니다." if kind in ("anchor", "reference") else "탐지 테스트 · 자동 입력 없음")
        if kind == "equipment":
            self.status.set("무기 검사 · 등록된 무기의 하단 슬롯을 검사합니다. YOLO·자동 입력 없음")
        self.refresh_summary()

    def _when_idle(self, callback):
        if self.runtime.phase == Phase.IDLE:
            callback()
        else:
            self._after_stop = callback
            self.stop_tracking("새 작업 준비 · 이전 작업 정지", preserve_next=True)

    def start_tracking(self, mode, from_shortcut=False):
        if self.runtime.phase in (Phase.STOPPING, Phase.RECOVERY):
            return
        if self.runtime.kind in ("test", "anchor", "reference", "sensitivity", "equipment", "pitch") and mode == "track":
            self.status.set("보정 또는 탐지 테스트를 종료한 뒤 자동 사냥을 시작하세요.")
            return
        if self.runtime.kind == "hunt":
            return
        if not self.hotkey_registered:
            self.status.set("단축키 및 알림 메뉴에서 시작·정지 단축키를 등록하세요.")
            return
        if self.anchor is None:
            self.select_page("calibration")
            self.status.set("먼저 발밑 보정을 진행하세요. 보정 완료 후 직접 사냥을 시작할 수 있습니다.")
            self.calibrate()
            return
        if mode == "track" and not self.control.sensitivity:
            self.select_page("calibration")
            self.status.set("마우스 감도 자동 보정 또는 직접 입력을 먼저 진행하세요.")
            return
        if mode == "calibrate":
            self.select_page("calibration")
            def start():
                self._begin_mode("sensitivity")
                self.status.set("감도 보정 · Roblox 창을 선택하고 마우스를 놓으세요. 이동·공격은 실행하지 않습니다.")
            self._when_idle(start)
        else:
            self._begin_mode("hunt")

    def toggle_tracking(self):
        if self.runtime.kind == "hunt" or self.runtime.phase == Phase.RECOVERY:
            self.stop_tracking("사용자 중지")
        elif self.runtime.phase != Phase.STOPPING:
            self.start_tracking("track")

    def fast_shortcut(self, name):
        if name != self.bound_hotkey:
            if name == getattr(self.shortcut, "secondary_name", None) and self.runtime.phase == Phase.HUNT:
                return "recovery" if self.equipment.request_forced_recovery() is not None else "ignore"
            return "ignore"
        with self.runtime.lock:
            if self.runtime.kind in ("hunt", "sensitivity", "recovery", "pitch"):
                self.runtime.stop("단축키 중지")
                self.toggle_request.set()
                return "stop"
            if self.runtime.phase != Phase.IDLE:
                return "ignore"
            return "toggle"

    def choose_shortcut(self, _event=None):
        if self.hotkey_field.get() == "직접 입력":
            self._shortcut_capture = self.shortcut.capture = object()
            self.hotkey_save_button.configure(text="직접 입력 취소")
            self.shortcut_status.set("입력 대기 중 · 키 또는 마우스 4·5번을 누르세요. 취소는 Esc입니다.")
        else:
            name = self.hotkey_field.get()
            if self._shortcut_capture is not None:
                self.cancel_shortcut_capture()
                self.hotkey_field.set(name)
            self.apply_shortcut_field()

    def cancel_shortcut_capture(self):
        self._shortcut_capture = self.shortcut.capture = None
        self.hotkey_field.set(self.preferences.hotkey)
        self.hotkey_save_button.configure(text="단축키 저장")
        self.shortcut_status.set(f"직접 입력 취소 · {self.preferences.hotkey}")

    def apply_shortcut_field(self):
        if self._shortcut_capture is not None:
            self.cancel_shortcut_capture()
            return False
        name = self.hotkey_field.get()
        previous = self.preferences
        try:
            updated = replace(previous, hotkey=name).validate()
            if not self.bind_shortcut(name):
                return False
            try:
                beta.save(self.beta_path, updated)
            except OSError:
                self.bind_shortcut(previous.hotkey)
                raise
            self.preferences = updated
            self.refresh_summary()
            self.shortcut_status.set(f"{name} 저장됨 · 시작·정지")
            return True
        except (OSError, ValueError) as exc:
            self.shortcut_status.set(f"단축키 저장 실패 · {exc}")
            return False
        finally:
            self.hotkey_field.set(self.preferences.hotkey)

    def poll_shortcut(self):
        while True:
            try:
                name, at, *action = self.shortcut.received.get_nowait()
            except Empty:
                break
            if getattr(self, "_shortcut_capture", None) is not None:
                continue
            if name not in (self.bound_hotkey, getattr(self.shortcut, "secondary_name", None)):
                continue
            self.shortcut_last.set(f"마지막 단축키 수신 {name} · {at}")
            operation = action[0] if action else self.fast_shortcut(name)
            if operation == "stop":
                self.stop_tracking("단축키 중지")
            elif operation == "toggle":
                self.toggle_tracking()
            elif operation == "recovery":
                self.status.set(self.runtime.reason)
                self.refresh_summary()
        if getattr(self, "_shortcut_capture", None) is None:
            return
        while True:
            try:
                token, name = self.shortcut.captured.get_nowait()
            except Empty:
                break
            if token is not self._shortcut_capture:
                continue
            self.cancel_shortcut_capture()
            if name is not None:
                self.hotkey_field.set(name)
                self.apply_shortcut_field()
            break

    def stop_tracking(self, reason, preserve_next=False):
        recording = getattr(self, "pitch_recording", None)
        if recording:
            recording.stop.set()
            self.finish_pitch_button.state(["disabled"])
            self._save_pitch_recording = False
        if not preserve_next:
            self._after_stop = None
        was_busy = self.runtime.phase != Phase.IDLE
        self.runtime.stop(reason)
        self._handled_stop = self.runtime.generation
        self.toggle_request.set()
        self.armed.clear()
        if was_busy:
            self.control_commands.put((self.control_session, "stop", reason))
        self._clear_results()
        self._control_dispatched = False
        self._start_deadline = None
        self._calibration_wait = None
        self.click_mode = None
        self.target_text.set("현재 목표 —")
        self.status.set(reason + " · 마지막 프레임을 유지합니다.")
        self.refresh_summary()
        self.schedule_redraw()

    def _dispatch_ready_control(self):
        if (self._control_dispatched or self.runtime.phase == Phase.RECOVERY
                or self.runtime.kind not in ("hunt", "sensitivity")):
            return
        scene = self.latest_scene[0]
        resuming = self.runtime.recovery_blocks_idle
        if not self.model_ready.is_set() or not self.runtime.activate(scene):
            if self._start_deadline and perf_counter() > self._start_deadline:
                reason = ("복구 실패 · 재개에 필요한 새 사냥 화면 확인 시간 초과" if resuming else
                          "준비 시간 초과 · 게임 창과 발밑 보정을 확인하세요.")
                if resuming:
                    self.equipment.report_recovery(reason)
                self.stop_tracking(reason)
            return
        mode = "track" if self.runtime.kind == "hunt" else "calibrate"
        attack = (AttackSettings(count=len(self.weapon_setup.attack_slots), cooldown_ms=self.control.weapon_cooldown_ms)
                  if mode == "track" and self.weapon_swap.get() else None)
        self._control_dispatched = True
        self._start_deadline = None
        self.armed.set()
        self.control_commands.put((self.control_session, "resume" if resuming else mode, (scene.hwnd, self.control, attack)))
        self.status.set("자동 사냥 재개 · 새 탐지 결과 확인" if resuming else
                        "새 탐지 결과 확인 완료 · Roblox 포커스 대기" if mode == "track" else "감도 보정 진행 중")
        self.refresh_summary()

    def toggle_test(self):
        if self.runtime.kind == "test":
            self.stop_tracking("탐지 테스트 종료")
        else:
            self._when_idle(lambda: self._begin_mode("test"))

    def toggle(self):
        self.toggle_test()

    def calibrate(self):
        self.select_page("calibration")
        def begin():
            self._begin_mode("anchor")
            pitch = simpledialog.askfloat("카메라 보정", "아래로 기울어진 각도(도)", parent=self.root,
                                          initialvalue=self.anchor.pitch if self.anchor else 25, minvalue=0, maxvalue=80)
            if pitch is None:
                self.cancel_calibration()
                return
            fov = simpledialog.askfloat("카메라 보정", "수직 시야각 FOV(도)", parent=self.root,
                                        initialvalue=self.anchor.fov if self.anchor else 70, minvalue=20, maxvalue=110)
            if fov is None:
                self.cancel_calibration()
                return
            if self.runtime.kind == "anchor":
                self.angles = pitch, fov
                self._calibration_wait = "feet"
                self.status.set("게임의 새 화면을 기다립니다. 표시되면 양발 사이 지면을 선택하세요.")
        self._when_idle(begin)

    def calibrate_respawn_pitch(self):
        self.select_page("calibration")

        def begin():
            if self.pitch_recording and self.pitch_recording.thread.is_alive():
                self.status.set("이전 피치 기록을 종료하는 중입니다.")
                return
            self._begin_mode("pitch")
            self._save_pitch_recording = False
            self._pitch_ready_reported = False
            self.finish_pitch_button.state(["!disabled"])
            self.pitch_recording = PitchRecording(
                lambda: self.feed_holder[0].latest_raw, self.runtime.generation,
                self.equipment.recovery.io, self.shortcut)
            self.status.set("부활 직후 시프트락을 켠 Roblox로 돌아가 잠시 기다린 뒤 위아래로 조절하세요.")

        self._when_idle(begin)

    def finish_respawn_pitch(self):
        recording = self.pitch_recording
        if self.runtime.kind != "pitch" or not recording:
            return
        if not recording.ready:
            self.status.set("시프트락 상태의 부활 화면을 먼저 확인하세요.")
            return
        self._save_pitch_recording = True
        recording.stop.set()

    def poll_respawn_pitch(self):
        recording = self.pitch_recording
        if self.runtime.kind != "pitch" or not recording:
            return
        if recording.thread.is_alive():
            if recording.ready and not self._pitch_ready_reported:
                self._pitch_ready_reported = True
                self.status.set("수직 마우스 입력 기록 중 · 조절한 뒤 Alt+Tab으로 돌아오세요.")
            return
        if recording.error:
            self.stop_tracking(f"부활 피치 보정 실패 · {recording.error}")
        elif self._save_pitch_recording and recording.result:
            self._save_pitch_recording = False
            if self.save_respawn_pitch(recording.result):
                self.pitch_counts_field.set(str(recording.result.counts))
                self.stop_tracking(f"부활 피치 저장 완료 · 다음 복구부터 {recording.result.counts:+d} counts 적용")
            else:
                self.stop_tracking("부활 피치 저장 실패 · 설정 파일을 확인하세요.")
        elif recording.result:
            self.status.set("수직 이동량 기록 완료 · 피치 보정 완료를 눌러 저장하세요.")

    def schedule_pitch_counts_save(self, *_):
        if self._pitch_counts_save is not None:
            self.root.after_cancel(self._pitch_counts_save)
        self._pitch_counts_save = self.root.after(450, self.commit_pitch_counts)

    def commit_pitch_counts(self, event=None):
        if self._pitch_counts_save is not None:
            self.root.after_cancel(self._pitch_counts_save)
            self._pitch_counts_save = None
        text = self.pitch_counts_field.get().strip()
        if not text and self.respawn_pitch is None:
            return
        try:
            counts = int(text, 10)
        except ValueError:
            self.save_status.set("수직 이동량에 부호를 포함한 정수 counts를 입력하세요.")
            return
        try:
            setting = RespawnPitch(counts)
        except ValueError as exc:
            self.save_status.set(str(exc))
            return
        if setting != self.respawn_pitch and self.save_respawn_pitch(setting):
            self.save_status.set(f"부활 피치 저장 완료 · 다음 복구부터 {counts:+d} counts 적용")
            self.refresh_summary()

    def set_reference(self):
        self.select_page("calibration")
        def begin():
            self._begin_mode("reference")
            self._calibration_wait = "reference"
            self.status.set("새 화면을 기다립니다. 표시되면 화면 기준점을 선택하세요.")
        self._when_idle(begin)

    def cancel_calibration(self):
        self.stop_tracking("보정 취소 · 대기 상태로 돌아갑니다.")

    def invalidate(self):
        self.stop_tracking("발밑 보정 해제")
        self.manual_reference = None
        self.store_anchor(None)
        self.refresh_summary()
        if self.frame is not None:
            self.show(self.frame)

    def calibration_click(self, event):
        if self.click_mode is None or self.frame is None or not hasattr(self, "transform"):
            return
        point = self.transform.to_source(event.x, event.y)
        if point is None:
            return
        try:
            if self.click_mode == "reference":
                self.manual_reference = point
                if self.anchor:
                    feet, _ = self.anchor.locate(self.frame)
                    self.store_anchor(Anchor.calibrate(self.frame, feet, self.anchor.pitch, self.anchor.fov, point))
            else:
                reference = self.manual_reference
                if reference is None and self.anchor:
                    reference = (self.anchor.reference_normalized[0] * self.frame.width,
                                 self.anchor.reference_normalized[1] * self.frame.height)
                anchor = Anchor.calibrate(self.frame, point, *self.angles, reference)
                if ground(point, self.frame.size, *self.angles) is None:
                    raise ValueError("발밑이 지평선에 너무 가깝습니다. 피치/FOV를 확인하세요.")
                self.store_anchor(anchor)
            self.stop_tracking("보정 저장 완료 · 결과를 확인한 뒤 직접 사냥을 시작하세요.")
            self.refresh_summary()
        except ValueError as exc:
            self.status.set(str(exc))

    def schedule_redraw(self, event=None):
        if self._redraw_id:
            self.root.after_cancel(self._redraw_id)
        self._redraw_id = self.root.after(35, self._redraw)

    def _redraw(self):
        self._redraw_id = None
        if self.display is not None:
            self.show(self.display, getattr(self, "display_overlay", None))
        else:
            self.canvas.delete("all")
            self.canvas.create_text(self.canvas.winfo_width()/2, self.canvas.winfo_height()/2,
                                    text="자동 사냥 시작 후 화면이 표시됩니다.\n처음 사용한다면 화면 및 위치 보정을 진행하세요.",
                                    fill=palette(self.preferences.theme)["muted"], font=("맑은 고딕", 11), justify="center", width=max(120, self.canvas.winfo_width()-50))

    def show(self, source, overlay=None):
        self.display = source
        self.display_overlay = overlay
        self.transform = ImageTransform.fit(source.size, (self.canvas.winfo_width(), self.canvas.winfo_height()))
        x, y, width, height = self.transform.bounds
        self.image_bounds = self.transform.bounds
        image = source.resize((width, height), Image.Resampling.BILINEAR)
        if overlay is not None and self.overlay_enabled.get():
            sx, sy = width/source.width, height/source.height
            feet, endpoint, labels = overlay
            point = lambda p: (p[0]*sx, p[1]*sy) if p is not None else None
            labels = [((box[0]*sx, box[1]*sy, box[2]*sx, box[3]*sy), text, hazard, projected)
                      for box, text, hazard, projected in labels]
            image = self.draw_preview(image, (point(feet), point(endpoint), labels))
        self.photo = ImageTk.PhotoImage(image, master=self.root)
        self.canvas.delete("all")
        self.canvas.create_image(x, y, image=self.photo, anchor="nw")

    def apply_control_fields(self):
        try:
            interval = int(self.shift_field.get())
            self.control = self.read_control({**asdict(self.control), "gain": self.gain_field.get(),
                                               "max_counts": self.counts_field.get(), "shift_interval": interval})
            self.save_control()
            self.status.set("이동 및 제어 설정 저장 완료")
        except ValueError as exc:
            messagebox.showerror("제어 설정", str(exc), parent=self.root)

    def apply_target_fields(self):
        try:
            rows = [{name: value.get() for name, value in row.items()} for row in self.target_fields]
            policies, resume = self.read_target_policies(rows, self.resume_field.get())
            self.control = replace(self.control, targets=policies, special_resume=resume)
            self.save_control()
            self.status.set("목표 설정 저장 완료")
        except ValueError as exc:
            messagebox.showerror("목표 설정", str(exc), parent=self.root)

    def apply_weapon_cooldown(self):
        try:
            cooldown = float(self.weapon_cooldown.get())
        except ValueError:
            messagebox.showerror("순환 쿨타임", "순환 쿨타임을 숫자로 입력해 주세요.", parent=self.root)
            return
        try:
            validate_swap_only_interval(cooldown)
        except ValueError as exc:
            messagebox.showerror("순환 쿨타임", str(exc), parent=self.root)
            return
        previous = self.control
        self.control = replace(self.control, weapon_cooldown_ms=cooldown)
        if not self.save_control():
            self.control = previous
            self.weapon_cooldown.set(f"{previous.weapon_cooldown_ms:g}")
            return
        self.update_weapon_interval_label()
        self.status.set("순환 쿨타임 저장 완료")

    def apply_preferences_fields(self):
        previous = self.preferences
        try:
            settings = beta.Preferences(previous.hotkey, self.alerts_field.get(), self.webhook_field.get().strip(),
                                        self.mention_field.get().strip(), previous.theme).validate()
            if not self.bind_shortcut(settings.hotkey):
                return False
            try:
                beta.save(self.beta_path, settings)
            except OSError:
                self.bind_shortcut(previous.hotkey)
                raise
            self.preferences = settings
            self.refresh_summary()
            self.save_status.set("단축키·알림 설정 저장 완료")
            return True
        except (OSError, ValueError) as exc:
            self.save_status.set(str(exc))
            return False

    def schedule_alert_save(self, *_):
        if self._alert_save_id:
            self.root.after_cancel(self._alert_save_id)
        def save():
            self._alert_save_id = None
            try:
                settings = replace(self.preferences, alerts=self.alerts_field.get(), webhook=self.webhook_field.get().strip(),
                                   user_id=self.mention_field.get().strip()).validate()
                beta.save(self.beta_path, settings)
                self.preferences = settings
                self.save_status.set("알림 설정 저장됨")
            except (OSError, ValueError):
                self.save_status.set("알림 설정 입력을 확인하세요.")
        self._pending_alert_save = save
        self._alert_save_id = self.root.after(500, save)

    def test_notification(self):
        if self.apply_preferences_fields():
            if not self.preferences.webhook:
                self.save_status.set("웹후크 URL을 입력하세요.")
                return
            self.save_status.set("테스트 메시지 전송 중")
            deliver(self.preferences, "설원 자동 사냥 · Discord 연결 테스트 메시지입니다.", self.alert_results, test=True)

    def apply_theme_choice(self):
        try:
            self.preferences = replace(self.preferences, theme=self.theme_field.get()).validate()
            beta.save(self.beta_path, self.preferences)
            apply_theme(self.root, self.preferences.theme)
            self.layout.retheme()
            self.equipment_panel.refresh_selection()
            self.schedule_redraw()
        except (OSError, ValueError) as exc:
            self.save_status.set(str(exc))

    def poll_tracking(self):
        self.poll_equipment()
        seconds = self.idle_status[0]
        self.idle_text.set("잠수 방지 대기 · 사냥과 독립 실행" if seconds is None else
                           f"다음 잠수 방지 점프 {seconds//60:02d}:{seconds%60:02d} · Roblox 활성 창에서 실행")
        while not self.endings.empty():
            event = self.endings.get_nowait()
            if self.preferences.alerts:
                deliver(self.preferences, termination_message(event), self.alert_results)
        while not self.alert_results.empty():
            self.save_status.set(self.alert_results.get_nowait())
        while True:
            try:
                session, mode, report = self.control_reports.get_nowait()
            except Empty:
                break
            if session != self.control_session:
                continue
            reason, target, yaw, held, lost, sensitivity = report
            if sensitivity is not None:
                self.save_sensitivity(sensitivity)
                self.refresh_summary()
            label = (f"{self.class_names[target.kind]} · 신뢰도 {target.confidence:.2f} · 거리 {target.distance:.2f} · 각도 {target.angle:+.1f}°"
                     if target else "—")
            self.target_text.set("현재 목표 " + label)
            self.control_status.set(f"{reason}\n목표 {label} · 유실 {lost:.2f}초\n회전 입력 {yaw:+d} · 이동 {held or '해제'}")
            if (not mode and self._control_dispatched and session == self.runtime.generation
                    and self.runtime.phase not in (Phase.RECOVERY, Phase.STOPPING)):
                self.stop_tracking(reason)

    def _consume_packet(self, packet):
        self.hardware.set(packet.hardware)
        if packet.generation != self.runtime.generation or self.runtime.phase == Phase.RECOVERY:
            return
        if packet.info.startswith("오류"):
            self.stop_tracking(packet.info)
            return
        if not self.enabled.is_set():
            return
        if packet.images:
            self.frame, overlay = packet.images
            self.show(self.frame, None if self.runtime.kind == "pitch" else overlay)
            if self._calibration_wait:
                self.click_mode, self._calibration_wait = self._calibration_wait, None
                self.enabled.clear()
                if self.feed_holder[0]:
                    self.feed_holder[0].reset()
                point = {"feet": "양발 사이 지면", "reference": "화면 기준점"}
                self.status.set(f"화면을 고정했습니다. {point[self.click_mode]}을 클릭하세요. 취소는 Esc입니다.")
                self.refresh_summary()
        elif self.runtime.kind and ("창" in packet.info or "오류" in packet.info or "최소화" in packet.info):
            if self.runtime.phase == Phase.PREPARING or self.runtime.kind == "pitch":
                self.status.set(packet.info + " · Roblox 창을 앞으로 가져오세요.")
            else:
                self.stop_tracking(packet.info + " · 게임 화면을 확인하세요.")
            return
        if packet.metrics:
            m = packet.metrics
            self.fps_text.set(f"{m['fps']:.1f}")
            self.inference_text.set(f"{m['inference']:.1f} ms")
            self.latency_text.set(f"{m['latency']:.1f} ms")
            self.capture_text.set(f"{m['capture']:.1f} ms")
            self.control_timing.set(packet.info)
        if self.enabled.is_set() and self.runtime.kind in ("test", "anchor", "reference", "equipment"):
            self.status.set(packet.info)

    def poll(self):
        self.poll_shortcut()
        self.poll_respawn_pitch()
        if (self.runtime.phase == Phase.PREPARING and self.control_session != self.runtime.generation):
            self._clear_results()
            self.control_session = self.runtime.generation
            self._control_dispatched = False
            self._start_deadline = perf_counter()+10
            self.status.set(self.runtime.reason)
            self.refresh_summary()
        self.poll_tracking()
        if self.runtime.phase == Phase.STOPPING:
            if getattr(self, "_handled_stop", None) != self.runtime.generation:
                self.stop_tracking(self.runtime.reason)
            if self.runtime.settle():
                self.refresh_summary()
                callback, self._after_stop = self._after_stop, None
                if callback and not self._closing:
                    callback()
        if self.runtime.kind in ("anchor", "reference", "equipment", "pitch") and not self.model_ready.is_set() and self.feed_holder[0]:
            raw = self.feed_holder[0].take(block=False)
            if raw is not None:
                self._consume_packet(DetectionPacket((raw.frame, None) if raw.frame is not None else None,
                                                      raw.capture_status, self.hardware.get(), raw.generation))
        try:
            self._consume_packet(self.output.get_nowait())
        except Empty:
            pass
        self._dispatch_ready_control()
        if self.runtime.phase == Phase.STOPPING:
            self.armed.clear()
            self.refresh_summary()
        elif self.phase_text.get() != self.runtime.phase.value:
            self.refresh_summary()
        try:
            self.save_status.set(self.saved.get_nowait())
            self.saving = False
            self.save_button.state(["!disabled"])
        except Empty:
            pass
        if not self._closing:
            self.poll_id = self.root.after(50, self.poll)

    def close(self):
        if self._pitch_counts_save is not None:
            self.commit_pitch_counts()
        if not self._closing:
            self._closing = True
            self.stop_tracking("프로그램 종료")
            if self._alert_save_id:
                self.root.after_cancel(self._alert_save_id)
                self._pending_alert_save()
            self.shortcut.close()
            self.stop.set()
            self.equipment.closing.set()
            self.enabled.set()
            if self.feed_holder[0]:
                self.feed_holder[0].closing.set()
            for identifier in (self.poll_id, self._redraw_id, self._alert_save_id):
                if identifier:
                    self.root.after_cancel(identifier)
        feed = self.feed_holder[0]
        if self.saving and not self.saved.empty():
            self.saving = False
        if (self.thread.is_alive() or self.control_thread.is_alive() or self.equipment.thread.is_alive()
                or (feed and feed.thread.is_alive()) or (self.pitch_recording and self.pitch_recording.thread.is_alive()) or self.saving):
            self.root.after(50, self.close)
        else:
            self.root.destroy()

    def show_guide(self):
        messagebox.showinfo("사용 설명서 · 초기 설정", "1. 시프트락·최대 줌아웃·고정 피치를 맞춥니다.\n"
            "2. 환경 설정 → 화면 및 위치 보정에서 발밑과 마우스 감도를 보정합니다.\n"
            "3. 목표 설정 → 탐지 설정에서 자동 입력 없이 탐지를 시험합니다.\n"
            "4. 무기 스왑에서 사용할 무기를 선택합니다.\n"
            "   1번은 고정 무기, 2번은 덫이며 선택 무기는 3~9, 0번을 사용합니다.\n"
            "5. 대시보드에서 자동 사냥을 시작하고 같은 버튼 또는 설정 단축키로 정지합니다.\n\n"
            "정상 기준이 확보되면 설정한 동시 유실 조건으로 사망을 판단합니다.\n"
            "무기 검사 전용 모드는 자동 입력 없이 판정만 표시합니다. 무기 설정에서 강제 사망 복구를 테스트할 수 있습니다.", parent=self.root)
