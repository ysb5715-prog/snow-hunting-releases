"""Desktop information hierarchy and responsive ttk pages, independent of hunting algorithms."""
import tkinter as tk
from tkinter import ttk

from preview_theme import palette

PAGES = (("dashboard", "대시보드"), ("calibration", "화면 및 위치 보정"), ("targets", "목표 설정"),
         ("movement", "이동 및 제어"), ("weapons", "무기 스왑"), ("hotkeys", "단축키"),
         ("theme", "테마"), ("notifications", "알림"))


class ScrollPage(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.body = ttk.Frame(self.canvas, padding=(0, 0, 16, 20))
        self.window = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.window, width=e.width))


def note(parent, text, row=0):
    label = ttk.Label(parent, text=text, style="Muted.TLabel", wraplength=510, justify="left")
    label.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(0, 18))
    parent.columnconfigure(0, weight=1)
    label.bind("<Configure>", lambda e: label.configure(wraplength=max(160, e.width)))
    return label


def field(parent, label, variable, row, detail=""):
    ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=7, padx=(0, 14))
    entry = ttk.Entry(parent, textvariable=variable, width=14)
    entry.grid(row=row, column=1, sticky="w", pady=7)
    if detail:
        ttk.Label(parent, text=detail, style="Muted.TLabel").grid(row=row, column=2, sticky="w", padx=12)
    return entry


class HuntingLayout:
    def __init__(self, app):
        self.app, self.root = app, app.root
        root = self.root
        root.title("설원 자동 사냥 · SB")
        scale = max(1., root.winfo_fpixels("1i") / 96)
        root.geometry(f"{min(round(1200*scale), root.winfo_screenwidth()-60)}x{min(round(800*scale), root.winfo_screenheight()-80)}")
        root.minsize(round(820*scale), round(620*scale))
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)
        sidebar = ttk.Frame(root, style="Sidebar.TFrame", padding=(14, 14))
        sidebar.grid(row=0, column=0, sticky="ns")
        sidebar.configure(width=round(182*scale))
        sidebar.grid_propagate(False)
        try:
            from app_identity import logo_photo
            self.brand_photo = logo_photo(root, (94, 63))
            ttk.Label(sidebar, image=self.brand_photo, style="Sidebar.TLabel").pack(anchor="w", pady=(0, 10))
        except (OSError, tk.TclError):
            pass
        ttk.Label(sidebar, text="SNOW HUNTING", style="Brand.TLabel").pack(anchor="w")
        ttk.Label(sidebar, text="SB AUTOMATION", style="SidebarMuted.TLabel").pack(anchor="w", pady=(4, 16))
        self.nav = {}
        dashboard_button = ttk.Button(sidebar, text="대시보드", style="Navigation.TButton", command=lambda: app.select_page("dashboard"))
        dashboard_button.pack(fill="x", pady=2)
        self.nav["dashboard"] = dashboard_button
        self.settings_open = True
        self.settings_button = ttk.Button(sidebar, text="▾ 환경 설정", style="Navigation.TButton", command=self.toggle_settings)
        self.settings_button.pack(fill="x", pady=2)
        self.settings_children = ttk.Frame(sidebar, style="Sidebar.TFrame")
        self.settings_children.pack(fill="x")
        for key, title in PAGES[1:]:
            button = ttk.Button(self.settings_children, text="  "+title, style="Navigation.TButton", command=lambda k=key: app.select_page(k))
            button.pack(fill="x", pady=2)
            self.nav[key] = button
        ttk.Label(sidebar, text="시작 · 정지", style="SidebarMuted.TLabel").pack(anchor="w", pady=(14, 4))
        ttk.Label(sidebar, textvariable=app.hotkey_text, style="Sidebar.TLabel").pack(anchor="w")
        body = ttk.Frame(root, padding=(24, 20, 24, 14))
        body.grid(row=0, column=1, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)
        header = ttk.Frame(body)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 18))
        header.columnconfigure(0, weight=1)
        self.heading = ttk.Label(header, text="대시보드", style="Title.TLabel")
        self.heading.grid(row=0, column=0, sticky="w")
        ttk.Label(header, textvariable=app.phase_text, style="State.TLabel").grid(row=1, column=0, sticky="w", pady=(4, 0))
        app.button = app.track_button = ttk.Button(header, text="자동 사냥 시작", style="Primary.TButton",
                                                 command=app.toggle_tracking, width=18)
        app.button.grid(row=0, column=1, rowspan=2, sticky="e", padx=(10, 0))
        metrics = ttk.Frame(body)
        metrics.grid(row=1, column=0, sticky="ew", pady=(0, 18))
        for i, (label, variable) in enumerate((("탐지 FPS", app.fps_text), ("추론 시간", app.inference_text),
                                              ("프레임 지연", app.latency_text), ("캡처 시간", app.capture_text))):
            metrics.columnconfigure(i, weight=1, uniform="metrics")
            block = ttk.Frame(metrics, style="Metric.TFrame", padding=(14, 10))
            block.grid(row=0, column=i, sticky="ew", padx=(0, 8 if i < 3 else 0))
            ttk.Label(block, text=label, style="MetricCaption.TLabel").pack(anchor="w")
            ttk.Label(block, textvariable=variable, style="Metric.TLabel").pack(anchor="w", pady=(4, 0))
        self.content = ttk.Frame(body)
        self.content.grid(row=2, column=0, sticky="nsew")
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(0, weight=1)
        self.pages, self.scrolls, self.preview_hosts = {}, {}, {}
        for key, _ in PAGES:
            page = ttk.Frame(self.content)
            page.grid(row=0, column=0, sticky="nsew")
            page.columnconfigure(0, weight=1)
            page.rowconfigure(0, weight=1)
            self.pages[key] = page
            if key == "targets":
                self.target_tabs = ttk.Notebook(page)
                self.target_tabs.grid(row=0, column=0, sticky="nsew")
                target_tab, detection_tab = ttk.Frame(self.target_tabs), ttk.Frame(self.target_tabs)
                self.target_tabs.add(target_tab, text="몬스터 목표 설정")
                self.target_tabs.add(detection_tab, text="탐지 설정")
                self.target_tabs.bind("<<NotebookTabChanged>>", self.target_tab_changed)
                for tab in (target_tab, detection_tab):
                    tab.rowconfigure(0, weight=1)
                    tab.columnconfigure(0, weight=1)
                scroll = ScrollPage(target_tab)
                scroll.grid(row=0, column=0, sticky="nsew")
                self.scrolls["targets"] = scroll
                detection_tab.columnconfigure(0, weight=0, minsize=round(265*scale))
                detection_tab.columnconfigure(1, weight=1)
                scroll = ScrollPage(detection_tab)
                scroll.configure(width=round(265*scale))
                scroll.grid_propagate(False)
                scroll.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
                self.scrolls["detection"] = scroll
                host = ttk.Frame(detection_tab)
                host.grid(row=0, column=1, sticky="nsew")
                host.columnconfigure(0, weight=1)
                host.rowconfigure(0, weight=1)
                self.preview_hosts[key] = host
            elif key == "calibration":
                page.columnconfigure(0, weight=0, minsize=round(265*scale))
                page.columnconfigure(1, weight=1)
                scroll = ScrollPage(page)
                scroll.configure(width=round(265*scale))
                scroll.grid_propagate(False)
                scroll.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
                self.scrolls[key] = scroll
                host = ttk.Frame(page)
                host.grid(row=0, column=1, sticky="nsew")
                host.columnconfigure(0, weight=1)
                host.rowconfigure(0, weight=1)
                self.preview_hosts[key] = host
            elif key == "dashboard":
                host = ttk.Frame(page)
                host.grid(row=0, column=0, sticky="nsew")
                host.columnconfigure(0, weight=1)
                host.rowconfigure(0, weight=1)
                self.preview_hosts[key] = host
            else:
                scroll = ScrollPage(page)
                scroll.grid(row=0, column=0, sticky="nsew")
                self.scrolls[key] = scroll
        self.preview = ttk.Frame(self.content, style="Panel.TFrame", padding=1)
        self.preview.columnconfigure(0, weight=1)
        self.preview.rowconfigure(1, weight=1)
        preview_header = ttk.Frame(self.preview, style="Panel.TFrame", padding=(12, 9))
        preview_header.grid(row=0, column=0, sticky="ew")
        preview_header.columnconfigure(0, weight=1)
        ttk.Label(preview_header, text="탐지 미리보기", style="Panel.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(preview_header, textvariable=app.preview_state, style="PanelMuted.TLabel").grid(row=0, column=1, sticky="e")
        app.canvas = tk.Canvas(self.preview, highlightthickness=0, borderwidth=0)
        app.canvas.grid(row=1, column=0, sticky="nsew")
        app.canvas.bind("<Button-1>", app.calibration_click)
        app.canvas.bind("<Configure>", app.schedule_redraw)
        dashboard = self.pages["dashboard"]
        detail = ttk.Frame(dashboard, padding=(0, 14, 0, 0))
        detail.grid(row=1, column=0, sticky="ew")
        for row, variable in enumerate((app.target_text, app.setup_text, app.features_text, app.idle_text)):
            label = ttk.Label(detail, textvariable=variable, wraplength=750, style="Muted.TLabel" if row else "TLabel")
            label.pack(anchor="w", fill="x", pady=3)
            label.bind("<Configure>", lambda e, w=label: w.configure(wraplength=max(200, e.width)))
        ttk.Label(detail, textvariable=app.equipment_text, style="Muted.TLabel", wraplength=750).pack(anchor="w", fill="x", pady=3)
        ttk.Button(detail, text="사용 설명서 · 초기 설정 안내", command=app.show_guide).pack(anchor="w", pady=4)
        self._detection()
        self._calibration()
        self._movement()
        self._targets()
        self._weapons()
        self._hotkeys()
        self._notifications()
        self._theme()
        footer = ttk.Frame(body, padding=(0, 12, 0, 0))
        footer.grid(row=3, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=app.hardware, style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        status = ttk.Label(footer, textvariable=app.status, wraplength=850, justify="left")
        status.grid(row=1, column=0, sticky="ew", pady=(5, 0))
        status.bind("<Configure>", lambda e: status.configure(wraplength=max(200, e.width)))
        self._disclaimer()
        root.bind_all("<MouseWheel>", self._wheel, add="+")
        self.show_page("dashboard")
        self.retheme()

    def _disclaimer(self):
        self.disclaimer_panel = ttk.Frame(self.root)
        self.disclaimer_panel.grid(row=1, column=0, columnspan=2, sticky="ew")
        ttk.Frame(self.disclaimer_panel, height=1, style="FooterRule.TFrame").pack(fill="x")
        copy = ttk.Frame(self.disclaimer_panel, padding=(24, 9, 24, 11))
        copy.pack(fill="x")
        copy.columnconfigure(0, weight=1)
        self.disclaimer_title = ttk.Label(copy, text="면책 안내", style="FooterTitle.TLabel")
        self.disclaimer_title.grid(row=0, column=0, sticky="w")
        from version_info import VERSION
        self.version_label = ttk.Label(copy, text="v"+VERSION, style="Footer.TLabel")
        self.version_label.grid(row=0, column=1, sticky="e", padx=(12, 0))
        self.disclaimer = ttk.Label(copy, text="사용 중 발생하는 모든 문제의 책임은 사용자에게 있음.",
                                    style="Footer.TLabel", justify="left", wraplength=700)
        self.disclaimer.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(3, 0))
        self.disclaimer.bind("<Configure>", lambda event: self.disclaimer.configure(wraplength=max(1, event.width)))
        self.creator = ttk.Label(copy, text="seong._.bin", style="Footer.TLabel")
        self.creator.grid(row=2, column=0, columnspan=2, sticky="e", pady=(6, 0))

    def _detection(self):
        a, b = self.app, self.scrolls["detection"].body
        note(b, "자동 입력 없이 인식 결과와 성능을 확인합니다. 이 화면을 벗어나면 테스트를 종료합니다.").configure(wraplength=235)
        a.test_button = ttk.Button(b, text="탐지 테스트 시작", command=a.toggle_test)
        a.test_button.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, 18))
        ttk.Label(b, text="클래스별 신뢰도", style="Section.TLabel").grid(row=2, column=0, sticky="w", pady=(0, 8))
        a.conf, a.conf_values = [], []
        for row, (name, value) in enumerate(zip(a.class_names, a.default_conf), 3):
            variable = tk.StringVar(value=f"{value:.2f}")
            a.conf_values.append(variable)
            entry = field(b, name, variable, row)
            a.conf.append(entry)
        ttk.Label(b, text="추론 이미지 크기").grid(row=8, column=0, sticky="w", pady=9)
        sizes = ttk.Combobox(b, textvariable=a.size, values=(640, 960, 1280), state="readonly", width=10)
        sizes.grid(row=8, column=1, sticky="w")
        sizes.bind("<<ComboboxSelected>>", a.configure)
        ttk.Button(b, text="탐지 설정 적용", command=a.configure).grid(row=9, column=0, columnspan=3, sticky="ew", pady=10)
        a.save_button = ttk.Button(b, text="표시한 원본 이미지 저장", command=a.save)
        a.save_button.grid(row=10, column=0, columnspan=3, sticky="ew", pady=4)
        ttk.Checkbutton(b, text="탐지 박스·방향 표시", variable=a.overlay_enabled, command=a.schedule_redraw).grid(row=16, column=0, columnspan=3, sticky="w", pady=8)
        ttk.Label(b, textvariable=a.save_status, wraplength=235, style="Muted.TLabel").grid(row=11, column=0, columnspan=3, sticky="w", pady=7)
        ttk.Label(b, text="진단 정보", style="Section.TLabel").grid(row=12, column=0, sticky="w", pady=(18, 8))
        for row, variable in enumerate((a.control_timing, a.control_status, a.shortcut_last), 13):
            ttk.Label(b, textvariable=variable, wraplength=235, style="Muted.TLabel").grid(row=row, column=0, columnspan=3, sticky="w", pady=6)

    def _calibration(self):
        a, b = self.app, self.scrolls["calibration"].body
        note(b, "시프트락·최대 줌아웃·고정 피치를 유지하세요. 보정은 사냥과 분리되며 완료 후 대기로 돌아갑니다.").configure(wraplength=235)
        ttk.Label(b, textvariable=a.setup_text, wraplength=235).grid(row=1, column=0, columnspan=3, sticky="w", pady=10)
        for row, (title, command) in enumerate((("1. 발밑 보정 시작", a.calibrate), ("화면 기준점 변경", a.set_reference),
                ("저장된 발밑 보정 해제", a.invalidate), ("2. 마우스 감도 자동 보정", lambda: a.start_tracking("calibrate")),
                ("마우스 감도 직접 입력", lambda: a._when_idle(a.manual_sensitivity)),
                ("부활 피치 보정 시작", a.calibrate_respawn_pitch), ("보정 취소", a.cancel_calibration)), 2):
            ttk.Button(b, text=title, command=command).grid(row=row, column=0, columnspan=3, sticky="ew", pady=5)
        a.finish_pitch_button = ttk.Button(b, text="피치 보정 완료", command=a.finish_respawn_pitch, state="disabled")
        a.finish_pitch_button.grid(row=9, column=0, columnspan=3, sticky="ew", pady=5)
        note(b, "부활 직후 카메라를 움직이기 전에 보정을 시작하세요. 시프트락 상태의 Roblox로 돌아가 "
                "1초 뒤 원하는 구도로 조절하고, Alt+Tab으로 돌아와 완료를 누르세요.", 10).configure(wraplength=235)
        a._pitch_counts_save = None
        a.pitch_counts_field = tk.StringVar(value=str(a.respawn_pitch.counts) if a.respawn_pitch else "")
        ttk.Label(b, text="수직 이동량 (counts)").grid(row=11, column=0, sticky="w", pady=5)
        pitch_counts = ttk.Entry(b, textvariable=a.pitch_counts_field, width=11)
        pitch_counts.grid(row=11, column=1, sticky="w", padx=6)
        a.pitch_counts_field.trace_add("write", a.schedule_pitch_counts_save)
        pitch_counts.bind("<Return>", a.commit_pitch_counts)
        pitch_counts.bind("<FocusOut>", a.commit_pitch_counts)
        note(b, "양수는 아래, 음수는 위, 0은 이동 없음입니다. 값은 자동 저장되며 다음 사망 복구에 적용됩니다.", 12
             ).configure(wraplength=235)

    def _movement(self):
        a, b = self.app, self.scrolls["movement"].body
        note(b, "기존 이동·회전 제어 알고리즘을 그대로 사용합니다. 설정 편집 시 진행 중인 사냥은 안전하게 정지합니다.")
        a.gain_field = tk.StringVar(value=str(a.control.gain))
        a.counts_field = tk.StringVar(value=str(a.control.max_counts))
        a.shift_field = tk.StringVar(value=str(a.control.shift_interval))
        field(b, "회전 반응 강도", a.gain_field, 1, "0.1 ~ 0.8")
        field(b, "회전량 상한", a.counts_field, 2, "1 ~ 80 · 기존 18Hz 환산 기준")
        field(b, "시프트락 갱신 간격", a.shift_field, 3, "초 · 0은 사용 안 함")
        ttk.Button(b, text="제어 설정 저장", command=a.apply_control_fields).grid(row=4, column=0, columnspan=2, sticky="w", pady=18)
        ttk.Label(b, textvariable=a.control_status, wraplength=600, style="Muted.TLabel").grid(row=5, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(b, text="잠수 방지 사용 · 9분 무입력 시 점프", variable=a.idle_enabled,
                        command=a.change_idle_setting).grid(row=6, column=0, columnspan=3, sticky="w", pady=18)
        ttk.Label(b, textvariable=a.idle_text, wraplength=520, style="Muted.TLabel").grid(row=7, column=0, columnspan=3, sticky="w")

    def _targets(self):
        a, b = self.app, self.scrolls["targets"].body
        note(b, "거리 단위는 카메라 높이에 대한 상대값입니다. 목표 선정과 전환 규칙은 기존 동작을 유지합니다.")
        a.target_fields = []
        for row, (label, policy) in enumerate(zip(a.class_names[:3], a.control.targets), 1):
            group = ttk.LabelFrame(b, text=label, padding=14)
            group.grid(row=row, column=0, columnspan=3, sticky="ew", pady=7)
            values = {}
            for i, (key, title) in enumerate((("approach", "접근 거리"), ("hold", "범위 유지 시간"), ("loss", "유실 유예 시간"))):
                variable = tk.StringVar(value=f"{getattr(policy, key):g}")
                field(group, title, variable, i, "초" if key != "approach" else "")
                values[key] = variable
            a.target_fields.append(values)
        a.resume_field = tk.StringVar(value=str(a.control.special_resume))
        field(b, "특수 몬스터 재접근 거리", a.resume_field, 4)
        ttk.Button(b, text="목표 설정 저장", command=a.apply_target_fields).grid(row=5, column=0, columnspan=2, sticky="w", pady=18)

    def _weapons(self):
        a, b = self.app, self.scrolls["weapons"].body
        note(b, "사냥 시작 전에 고정 무기와 선택한 추가 무기를 아래에 표시된 슬롯에 직접 장착하세요.")
        controls = ttk.Frame(b)
        controls.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        a.weapon_toggle = ttk.Checkbutton(controls, text="자동 사냥 중 무기 스왑 사용", variable=a.weapon_swap, command=a.save_control)
        a.weapon_toggle.grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))
        a.weapon_cooldown = tk.StringVar(value=f"{a.control.weapon_cooldown_ms:g}")
        ttk.Label(controls, text="순환 쿨타임 (ms)").grid(row=1, column=0, sticky="w", padx=(0, 10))
        a.weapon_cooldown_field = ttk.Entry(controls, textvariable=a.weapon_cooldown, width=9)
        a.weapon_cooldown_field.grid(row=1, column=1, sticky="w")
        a.weapon_cooldown_button = ttk.Button(controls, text="적용", command=a.apply_weapon_cooldown)
        a.weapon_cooldown_button.grid(row=1, column=2, sticky="w", padx=8)
        ttk.Label(controls, textvariable=a.weapon_interval_label).grid(row=1, column=3, sticky="w")
        from equipment_ui import EquipmentPanel
        a.equipment_panel = EquipmentPanel(b, a)
        a.equipment_panel.grid(row=2, column=0, columnspan=3, sticky="ew")

    def _hotkeys(self):
        a, b = self.app, self.scrolls["hotkeys"].body
        note(b, "버튼과 단축키가 같은 사냥 시작·정지 흐름을 사용합니다. 보정·탐지 테스트 중에는 사냥을 시작하지 않습니다.")
        a.hotkey_field = tk.StringVar(value=a.preferences.hotkey)
        ttk.Label(b, text="시작 · 정지 단축키").grid(row=1, column=0, sticky="w", pady=8)
        choice = ttk.Combobox(b, textvariable=a.hotkey_field, values=a.hotkey_choices,
                              state="readonly", width=22, height=len(a.hotkey_choices))
        choice.grid(row=1, column=1, sticky="w")
        choice.bind("<<ComboboxSelected>>", a.choose_shortcut)
        a.hotkey_save_button = ttk.Button(b, text="단축키 저장", command=a.apply_shortcut_field)
        a.hotkey_save_button.grid(row=2, column=0, sticky="w", pady=16)
        ttk.Label(b, textvariable=a.shortcut_status, wraplength=520).grid(row=3, column=0, columnspan=3, sticky="w")
        ttk.Label(b, textvariable=a.shortcut_last, wraplength=520, style="Muted.TLabel").grid(row=4, column=0, columnspan=3, sticky="w", pady=8)

    def _notifications(self):
        a, b = self.app, self.scrolls["notifications"].body
        note(b, "사냥 종료 알림 설정을 관리합니다. 사용자의 웹후크는 기존 DPAPI 방식으로 저장합니다.")
        a.alerts_field = tk.BooleanVar(value=a.preferences.alerts)
        ttk.Checkbutton(b, text="비정상 사냥 종료 시 Discord 알림", variable=a.alerts_field).grid(row=2, column=0, columnspan=3, sticky="w", pady=12)
        a.webhook_field = tk.StringVar(value=a.preferences.webhook)
        a.mention_field = tk.StringVar(value=a.preferences.user_id)
        secret = field(b, "웹후크 URL", a.webhook_field, 3)
        secret.configure(show="•", width=38)
        field(b, "멘션할 사용자 ID", a.mention_field, 4, "선택")
        ttk.Button(b, text="알림 저장", command=a.apply_preferences_fields).grid(row=5, column=0, sticky="w", pady=16)
        ttk.Button(b, text="테스트 메시지 전송", command=a.test_notification).grid(row=5, column=1, sticky="w", pady=16)
        ttk.Label(b, textvariable=a.shortcut_status, wraplength=600).grid(row=6, column=0, columnspan=3, sticky="w", pady=6)
        ttk.Label(b, textvariable=a.save_status, wraplength=600, style="Muted.TLabel").grid(row=7, column=0, columnspan=3, sticky="w", pady=6)

    def _theme(self):
        a, b = self.app, self.scrolls["theme"].body
        note(b, "사용자 설정은 기존 AppData에 저장하며 업데이트해도 유지합니다.")
        ttk.Label(b, text="화면 테마", style="Section.TLabel").grid(row=1, column=0, sticky="w", pady=(6, 12))
        for row, (label, value) in enumerate((("라이트", "light"), ("다크", "dark")), 2):
            ttk.Radiobutton(b, text=label, variable=a.theme_field, value=value, command=a.apply_theme_choice).grid(row=row, column=0, sticky="w", pady=6)

    def _wheel(self, event):
        key = getattr(self.app, "page", "dashboard")
        if key == "targets" and self.target_tabs.index("current") == 1:
            key = "detection"
        scroll = self.scrolls.get(key)
        if scroll and scroll.winfo_ismapped() and scroll.canvas.yview() != (0., 1.):
            scroll.canvas.yview_scroll(-int(event.delta/120), "units")

    def toggle_settings(self):
        self.settings_open = not self.settings_open
        if self.settings_open:
            self.settings_children.pack(fill="x", after=self.settings_button)
        else:
            self.settings_children.pack_forget()
        self.settings_button.configure(text=("▾" if self.settings_open else "▸")+" 환경 설정")

    def target_tab_changed(self, event=None):
        if self.target_tabs.index("current") == 0 and self.app.runtime.kind == "test":
            self.app.stop_tracking("몬스터 목표 설정으로 이동 · 탐지 테스트 종료")

    def show_page(self, key):
        if key != "dashboard" and not self.settings_open:
            self.toggle_settings()
        self.preview.grid_forget()
        for page in self.pages.values():
            page.grid_remove()
        self.pages[key].grid()
        if key in self.preview_hosts:
            self.preview.grid(in_=self.preview_hosts[key], row=0, column=0, sticky="nsew")
        self.heading.configure(text=dict(PAGES)[key])
        for name, button in self.nav.items():
            button.configure(style="SelectedNavigation.TButton" if name == key else "Navigation.TButton")

    def retheme(self):
        colors = palette(self.app.preferences.theme)
        style = ttk.Style(self.root)
        style.configure("Footer.TLabel", foreground=colors["muted"], font=("맑은 고딕", 8))
        style.configure("FooterTitle.TLabel", foreground=colors["muted"], font=("맑은 고딕", 8, "bold"))
        style.configure("FooterRule.TFrame", background=colors["edge"])
        self.app.canvas.configure(background=colors["preview"])
        for scroll in self.scrolls.values():
            scroll.canvas.configure(background=colors["background"])
