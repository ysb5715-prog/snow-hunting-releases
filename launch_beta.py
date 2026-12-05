"""Entry point for the single-file Windows beta."""
import logging
import os
from pathlib import Path
import sys


def main():
    user_data = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "SnowHunting"
    user_data.mkdir(parents=True, exist_ok=True)
    log = (user_data / "beta.log").open("w", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log
    os.environ.setdefault("YOLO_CONFIG_DIR", str(user_data / "Ultralytics"))
    from multiprocessing import freeze_support
    freeze_support()
    if "--diagnostics" in sys.argv:
        from release_diagnostics import main as diagnostics
        diagnostics()
        return
    from detect_live import Preview, tk, physical_pixels, CALIBRATION_LOG
    CALIBRATION_LOG.addHandler(logging.StreamHandler(log))
    CALIBRATION_LOG.setLevel(logging.INFO)
    physical_pixels()
    from app_identity import prepare_process
    prepare_process()
    if getattr(sys, "frozen", False):
        folder = Path(sys.executable).resolve().parent
        install_root = folder.parent.parent
        trust = Path(sys._MEIPASS) / "release_config.json"
        if folder.parent.name == "versions" and trust.is_file():
            def refresh_branding():
                try:
                    import json
                    from release_core import Installation
                    from launcher_branding import refresh_launcher, shortcut
                    config = json.loads(trust.read_bytes())
                    install = Installation(install_root, config["public_key"], config["repository"])
                    if refresh_launcher(install) and "--smoke-test" not in sys.argv:
                        shortcut(install_root)
                except Exception as exc:
                    print("LAUNCHER_ICON_REFRESH_DEFERRED", type(exc).__name__, flush=True)
            import threading
            threading.Thread(target=refresh_branding, name="launcher-branding", daemon=True).start()
    root = tk.Tk()
    app = Preview(root)
    smoke = "--smoke-test" in sys.argv
    smoke_failed = False
    if smoke:
        app.idle_options[0] = False
        app.probe[0].set()
    def ready():
        nonlocal smoke_failed
        if app.model_ready.is_set() and (not smoke or app.probe[1].is_set()):
            if smoke and (app.probe[2] or not app.hotkey_registered):
                smoke_failed = True
                print("SMOKE_FAILED", app.probe[2] or app.shortcut_status.get(), flush=True)
                app.close()
                return
            if "--ready-file" in sys.argv:
                path = Path(sys.argv[sys.argv.index("--ready-file") + 1])
                path.write_text("GUI_MODEL_READY", encoding="ascii")
            if smoke:
                root.after(500, app.close)
        elif not app.thread.is_alive():
            print("MODEL_START_FAILED", flush=True)
            app.close()
        else:
            root.after(100, ready)
    root.after(100, ready)
    root.mainloop()
    if smoke_failed:
        raise SystemExit(1)
    print("BETA_EXIT_OK", flush=True)


if __name__ == "__main__":
    try:
        if getattr(sys, "frozen", False):
            from release_core import instance_lock
            data = Path(os.environ["LOCALAPPDATA"]) / "SnowHunting"
            with instance_lock(data / "app.lock"):
                main()
        else:
            main()
    except Exception:
        import traceback
        traceback.print_exc()
        from tkinter import messagebox
        messagebox.showerror("설원 자동 사냥", "실행 오류가 발생했습니다. 사용자 폴더의 SnowHunting/beta.log를 확인하세요.")
        raise
