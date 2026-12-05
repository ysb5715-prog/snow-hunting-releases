"""Preview and dialog palette, including the native Tk children of simpledialog."""
from tkinter import ttk


def palette(theme):
    dark = theme == "dark"
    return dict(zip(("background", "text", "field", "button", "hover", "muted", "edge", "accent", "sidebar", "panel", "preview"),
                    ("#202224", "#eeeeee", "#191b1d", "#343739", "#44484b", "#a9afb3", "#45494c", "#536b5b", "#181a1c", "#292c2e", "#141618") if dark else
                    ("#f4f4f2", "#25292b", "#ffffff", "#e6e7e4", "#d9ddda", "#636b70", "#d3d6d2", "#44634e", "#e7e9e5", "#ffffff", "#e2e5e1")))


def apply_theme(root, theme):
    c = palette(theme)
    bg, text, field, button, hover, muted, edge, accent = (c[k] for k in
        ("background", "text", "field", "button", "hover", "muted", "edge", "accent"))
    root.configure(background=bg)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=bg, foreground=text, fieldbackground=field,
                    font=("맑은 고딕", 10),
                    bordercolor=edge, lightcolor=edge, darkcolor=edge, arrowcolor=text,
                    selectbackground=accent, selectforeground="white", insertcolor=text)
    for widget in ("TButton", "TCombobox", "TCheckbutton"):
        style.configure(widget, background=bg if widget == "TCheckbutton" else button)
        style.map(widget, background=[("pressed", accent), ("active", hover)],
                  foreground=[("disabled", muted), ("pressed", "white")])
    style.map("TCombobox", fieldbackground=[("readonly", field)], foreground=[("readonly", text)])
    style.configure("TCheckbutton", indicatorbackground=field, indicatorforeground=text)
    style.map("TCheckbutton", indicatorbackground=[("selected", accent)], indicatorforeground=[("selected", "white")])
    style.configure("TButton", padding=(12, 8), borderwidth=0)
    style.configure("TEntry", padding=5)
    style.configure("Title.TLabel", font=("맑은 고딕", 20, "bold"))
    style.configure("Section.TLabel", font=("맑은 고딕", 11, "bold"))
    style.configure("Muted.TLabel", foreground=muted)
    style.configure("State.TLabel", foreground=muted)
    style.configure("Primary.TButton", background=accent, foreground="white", padding=(18, 13), font=("맑은 고딕", 11, "bold"))
    style.map("Primary.TButton", background=[("disabled", button), ("active", hover)])
    style.configure("Stop.TButton", background="#864b43", foreground="white", padding=(18, 13))
    for prefix, background in (("Sidebar", c["sidebar"]), ("Panel", c["panel"]), ("Metric", c["panel"])):
        style.configure(f"{prefix}.TFrame", background=background)
        style.configure(f"{prefix}.TLabel", background=background)
        style.configure(f"{prefix}Muted.TLabel", background=background, foreground=muted)
    style.configure("Brand.TLabel", background=c["sidebar"], font=("Segoe UI", 11, "bold"))
    style.configure("MetricCaption.TLabel", background=c["panel"], foreground=muted, font=("맑은 고딕", 9))
    style.configure("Metric.TLabel", font=("Segoe UI", 17, "bold"))
    style.configure("Navigation.TButton", background=c["sidebar"], anchor="w", padding=(10, 6))
    style.configure("SelectedNavigation.TButton", background=button, anchor="w", padding=(10, 6), font=("맑은 고딕", 10, "bold"))
    for cls in ("Frame", "Toplevel", "Canvas", "Label", "Button", "Entry", "Listbox", "Text"):
        fill = field if cls in ("Entry", "Listbox", "Text") else button if cls == "Button" else bg
        root.option_add(f"*{cls}.background", fill)
        root.option_add(f"*{cls}.foreground", text)
    for key, color in (("insertBackground", text), ("selectBackground", accent), ("selectForeground", "white"),
                       ("activeBackground", hover), ("activeForeground", text)):
        root.option_add(f"*{key}", color)
    # Tk's combobox keeps its popup list across theme changes.
    def update(widget):
        for child in widget.winfo_children():
            if child.winfo_class() == "Canvas":
                child.configure(background=bg)
            elif child.winfo_class() == "TCombobox":
                path = root.tk.call("ttk::combobox::PopdownWindow", str(child))
                root.tk.call(f"{path}.f.l", "configure", "-background", field, "-foreground", text,
                             "-selectbackground", accent, "-selectforeground", "white")
            update(child)
    update(root)
