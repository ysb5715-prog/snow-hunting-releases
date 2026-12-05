"""Weapon selection, death detection settings and diagnostics."""
from dataclasses import replace
from tkinter import ttk, messagebox
import tkinter as tk
from tkinter import font as tkfont

from PIL import Image, ImageTk

from preview_theme import palette
from runtime_session import Phase
from weapon_catalog import USER_SLOTS

RECOVERY_SHORTCUTS = ("Ctrl+Shift+F8", "Ctrl+Alt+Shift+F8")


class EquipmentPanel(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.columnconfigure(0, weight=1)
        self.summary = tk.StringVar()
        ttk.Label(self, text="추가 사용 무기", style="Section.TLabel").grid(row=0, column=0, sticky="w", pady=(16, 4))
        ttk.Label(self, textvariable=self.summary, style="Muted.TLabel", wraplength=520).grid(row=1, column=0, sticky="ew")
        self.grid_panel = ttk.Frame(self)
        self.grid_panel.grid(row=2, column=0, sticky="ew", pady=10)
        self.cards, self.photos = {}, {}
        for weapon in app.weapon_catalog:
            with Image.open(weapon.template) as original:
                thumbnail = original.convert("RGBA")
            thumbnail.thumbnail((54, 54), Image.Resampling.LANCZOS)
            self.photos[weapon.identifier] = ImageTk.PhotoImage(thumbnail, master=app.root)
            card = ttk.Frame(self.grid_panel, padding=(3, 2))
            picture = ttk.Frame(card, width=58, height=58)
            picture.pack()
            picture.pack_propagate(False)
            ttk.Label(picture, image=self.photos[weapon.identifier]).pack(expand=True)
            selected = tk.BooleanVar(master=card)
            identifier = weapon.identifier
            check = ttk.Checkbutton(card, text="사용", variable=selected,
                                    command=lambda name=identifier: app.choose_weapon(name))
            check.pack()
            self.cards[identifier] = card, selected, check
        self.grid_panel.bind("<Configure>", self.reflow)
        self.debug = ttk.LabelFrame(self, text="사망 감지 설정", padding=12)
        self.debug.grid(row=3, column=0, sticky="ew", pady=12)
        self.debug.columnconfigure(0, weight=1)
        fields = (("threshold", "매칭 임계값", float), ("lost_seconds", "유실 지속 시간 (초)", float),
                  ("respawn_seconds", "부활 대기 시간 (초)", float))
        self.fields = {}
        for row, (field, label, parse) in enumerate(fields):
            variable = tk.StringVar(value=str(getattr(app.weapon_setup, field)))
            self.fields[field] = (label, variable, parse)
            ttk.Label(self.debug, text=label).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Entry(self.debug, textvariable=variable, width=10).grid(row=row, column=1, sticky="w")
        ttk.Button(self.debug, text="사망 감지 설정 저장", command=self.save_detection).grid(row=5, column=0, sticky="w", pady=8)
        self.test_button = ttk.Button(self.debug, text="무기 검사 시작 · 자동 입력 없음", command=app.toggle_equipment_test)
        self.test_button.grid(row=6, column=0, columnspan=2, sticky="ew", pady=4)
        self.recovery_button = ttk.Button(self.debug, text="강제 사망 복구 테스트", command=app.force_recovery_test)
        self.recovery_button.grid(row=7, column=0, columnspan=2, sticky="ew", pady=4)
        self.recovery_shortcut = tk.StringVar()
        ttk.Label(self.debug, textvariable=self.recovery_shortcut, style="Muted.TLabel", wraplength=520).grid(
            row=8, column=0, columnspan=2, sticky="ew")
        controls = ttk.Frame(self.debug)
        controls.grid(row=9, column=0, columnspan=2, sticky="ew")
        ttk.Button(controls, text="검사 보류", command=lambda: app.equipment.pause(True)).pack(side="left", pady=6)
        ttk.Button(controls, text="검사 재개 · 인벤토리 닫힘 확인", command=lambda: app.equipment.pause(False)).pack(side="left", padx=6)
        ttk.Label(self.debug, text="사용 슬롯에 실제 장착된 무기를 확인한 뒤, 한 개라도 유실이 확정되면 복구합니다.\n"
                  "메뉴와 인벤토리를 닫으면 무기 검사가 자동으로 재개됩니다.",
                  style="Muted.TLabel", wraplength=520).grid(row=10, column=0, columnspan=2, sticky="ew", pady=5)
        ttk.Label(self.debug, textvariable=app.equipment_text, wraplength=520).grid(row=11, column=0, columnspan=2, sticky="ew", pady=8)
        self.table = ttk.Treeview(self.debug, columns=("slot", "present", "score"), show="headings", height=8)
        for key, label in (("present", "감지"), ("score", "점수"), ("slot", "현재 슬롯")):
            self.table.heading(key, text=label)
            self.table.column(key, width=75, minwidth=55, anchor="center")
        self.table.grid(row=12, column=0, columnspan=2, sticky="ew")
        self.preview = ttk.Label(self.debug)
        self.preview.grid(row=13, column=0, columnspan=2, sticky="w", pady=8)
        self._last_status = None
        self.refresh_selection()

    def reflow(self, event=None):
        columns = max(1, min(7, self.grid_panel.winfo_width()//91))
        for i, (card, *_) in enumerate(self.cards.values()):
            card.grid(row=i//columns, column=i % columns, sticky="nsew", padx=3, pady=3)
        for i in range(7):
            self.grid_panel.columnconfigure(i, weight=1 if i < columns else 0, uniform="weapon" if i < columns else "")

    def refresh_selection(self):
        app, setup = self.app, self.app.weapon_setup
        slots = ", ".join(map(str, setup.attack_slots))
        disabled = "\n추가 무기가 0개면 무기 소실 기반 사망 감지와 자동 복구를 사용할 수 없습니다." if not setup.selected else ""
        self.summary.set(f"추가 {len(setup.selected)}/{len(USER_SLOTS)}개 · 공격 슬롯 {slots}{disabled}")
        colors = palette(app.preferences.theme)
        style = ttk.Style(app.root)
        style.configure("Equipment.Treeview", background=colors["field"], fieldbackground=colors["field"], foreground=colors["text"])
        font = tkfont.Font(root=app.root, font=style.lookup("Equipment.Treeview", "font"))
        style.configure("Equipment.Treeview", rowheight=max(24, font.metrics("linespace")+8))
        style.configure("Equipment.Treeview.Heading", background=colors["button"], foreground=colors["text"])
        style.map("Equipment.Treeview", background=[("selected", colors["accent"])], foreground=[("selected", "white")])
        self.table.configure(style="Equipment.Treeview", height=8)
        for identifier, (_, selected, _) in self.cards.items():
            selected.set(identifier in setup.selected)
        self._last_status = None

    def set_selection_enabled(self, enabled):
        for _, _, check in self.cards.values():
            check.state(["!disabled"] if enabled else ["disabled"])

    def save_detection(self):
        try:
            values = {}
            for field, (label, variable, parse) in self.fields.items():
                try:
                    values[field] = parse(variable.get())
                except ValueError:
                    raise ValueError(f"{label}에 숫자를 입력하세요.") from None
            setup = replace(self.app.weapon_setup, **values).validate()
            self.app.store_weapon_setup(setup)
        except ValueError as exc:
            messagebox.showerror("사망 감지 설정", str(exc), parent=self.app.root)

    def update_status(self, status):
        phase = self.app.runtime.phase
        self.recovery_button.configure(text="복구 중지" if phase == Phase.RECOVERY else "강제 사망 복구 테스트")
        can_test = phase == Phase.RECOVERY or (bool(self.app.weapon_setup.selected) and phase in (Phase.IDLE, Phase.EQUIPMENT, Phase.HUNT))
        self.recovery_button.state(["!disabled"] if can_test else ["disabled"])
        binding = getattr(self.app.shortcut, "secondary_name", None)
        hint = f"사냥 중 Roblox에서 {binding} · 대기 중 버튼을 누른 뒤 Roblox에 포커스를 주세요." if binding else (
            "대기 중 버튼을 누른 뒤 Roblox에 포커스를 주세요. 사냥 중 테스트 단축키는 등록되지 않았습니다.")
        if self.recovery_shortcut.get() != hint:
            self.recovery_shortcut.set(hint)
        self.test_button.configure(text="무기 검사 종료" if self.app.runtime.kind == "equipment" else "무기 검사 시작 · 자동 입력 없음")
        if status is self._last_status:
            return
        self._last_status = status
        self.table.delete(*self.table.get_children())
        matches = {m.slot: m for m in status.matches if m.present is True}
        for number in self.app.weapon_setup.slots:
            match = matches.get(number)
            self.table.insert("", "end", values=(number, "무기 있음" if match else "미확인",
                                                 f"{match.score:.3f}" if match else "—"))
        if status.image is not None:
            image = status.image.copy()
            image.thumbnail((520, 100), Image.Resampling.BILINEAR)
            self.status_photo = ImageTk.PhotoImage(image, master=self.app.root)
            self.preview.configure(image=self.status_photo)
        else:
            self.preview.configure(image="")


class EquipmentActions:
    def force_recovery_test(self):
        if self.runtime.phase == Phase.RECOVERY:
            self.stop_tracking("사용자 중지 · 복구 종료")
        elif self.equipment.request_forced_recovery() is None:
            self.save_status.set("추가 무기를 선택한 뒤 대기·무기 검사·자동 사냥 상태에서 테스트할 수 있습니다.")
        else:
            self.status.set(self.runtime.reason)
            self.refresh_summary()

    def store_weapon_setup(self, setup):
        setup.validate()
        from dataclasses import asdict
        if not self.write_config(self.control_path, {**asdict(self.control), "motion_version": 2,
                                                 "weapon_swap": self.weapon_swap.get(), "weapons": setup.as_dict()}):
            self.equipment_panel.refresh_selection()
            return
        self.weapon_setup = setup
        self.equipment.configure(setup)
        self.update_weapon_interval_label()
        self.equipment_panel.refresh_selection()
        self.refresh_summary()
        self.save_status.set("사용 무기 및 사망 감지 설정 저장 완료")

    def choose_weapon(self, identifier):
        try:
            self.store_weapon_setup(self.weapon_setup.choose(identifier))
        except ValueError as exc:
            self.save_status.set(str(exc))
            self.equipment_panel.refresh_selection()
            messagebox.showinfo("사용 무기 설정", str(exc), parent=self.root)

    def toggle_equipment_test(self):
        if self.runtime.kind == "equipment":
            self.stop_tracking("무기 검사 종료")
        else:
            self._when_idle(lambda: self._begin_mode("equipment"))

    def poll_equipment(self):
        status = self.equipment.status
        active = self.runtime.kind in ("hunt", "equipment") and status.generation == self.runtime.generation
        progress = self.equipment.recovery_state
        if self.runtime.phase not in (Phase.RECOVERY, Phase.PREPARING, Phase.STOPPING, Phase.IDLE):
            if self.runtime.phase == Phase.HUNT:
                progress = ("무기 상태 확인 · 사냥 입력 일시정지" if self.runtime.hunt_input_paused else "자동 사냥 중")
            else:
                progress = ""
        count = sum(m.present is True for m in status.matches) if active else 0
        pending = sum(m.present is None for m in status.matches) if active else 0
        detector = ("추가 무기 없음 · 지원 안 함" if not self.weapon_setup.selected else
                    "동작" if active and status.armed else "장착 확인 대기")
        text = (f"등록 {len(self.weapon_catalog)} · 추가 사용 {len(self.weapon_setup.selected)} · 감지 {count} · "
                                f"유실 {status.lost if active else 0} · 미확인 {pending} · 유실 지속 {status.lost_seconds if active else 0:.2f}초\n"
                                f"{status.state if active else '검사 대기'} · 슬롯 검사 {'가능' if active and status.available else '보류'} · "
                                f"사망 감지 {detector} · {status.duration_ms:.1f}ms\n"
                                f"{status.reason if active else '무기 스왑 메뉴에서 검사할 수 있습니다.'}")
        if progress:
            text = progress + "\n" + text
        if self.equipment_text.get() != text:
            self.equipment_text.set(text)
        if self.page == "weapons":
            from equipment_monitor import EquipmentStatus
            self.equipment_panel.update_status(status if active and status.generation == self.runtime.generation else EquipmentStatus())
