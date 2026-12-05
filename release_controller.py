"""Versioned updater and first-install entry point; Tk stays on its main thread."""
import argparse
import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
import sys
import threading
import time
import uuid

from release_core import (Installation, atomic_json, download, fetch_manifest, instance_lock,
                          latest, slot_id, slot_path, version)


def bundled(name):
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / name


def start_app(install, report, smoke=False):
    state = install.state()
    folder = slot_path(install.root, state["current"])
    ready = install.root / ("ready-" + uuid.uuid4().hex)
    args = [str(folder / "SnowHuntingApp.exe"), "--ready-file", str(ready)]
    if smoke:
        args.append("--smoke-test")
    env = os.environ.copy()
    # PyInstaller onefile parent must not reuse its temporary interpreter for children.
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    child = subprocess.Popen(args, cwd=folder, env=env)
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if ready.exists():
                install.acknowledge()
                return child
            if child.poll() is not None:
                raise RuntimeError(f"새 버전 실행 실패 (종료 코드 {child.returncode})")
            time.sleep(.1)
        raise TimeoutError("새 버전의 모델·GUI 준비 확인 시간 초과")
    except Exception:
        child.terminate()
        child.wait(timeout=15)
        raise
    finally:
        ready.unlink(missing_ok=True)


from launcher_branding import shortcut, refresh_launcher


def run(install, config, report, args):
    install.recover()
    state = install.state()
    current = install.manifest(state["current"])["version"] if state else "미설치"
    try:
        if args.installer:
            assets = args.assets_dir or bundled("release-assets")
            raw, sig = (assets / "manifest.json").read_bytes(), (assets / "manifest.sig").read_bytes()
            from release_core import verify_manifest
            manifest = verify_manifest(raw, sig, install.key, install.repo)
            if not args.assets_dir and not args.offline:
                try:
                    _, newest = latest(install.repo, install.key)
                    if version(newest) > version(manifest["version"]):
                        raw, sig, manifest = fetch_manifest(install.repo, newest, install.key)
                except (OSError, ValueError):
                    pass  # The signed embedded version is still installable.
            if state and version(manifest["version"]) < version(current):
                raise ValueError("현재 설치된 상위 버전을 유지합니다.")
            report("설치 파일 검증 중", 0, 0, 0, current, manifest["version"])
            base = f'https://github.com/{install.repo}/releases/download/v{manifest["version"]}/'

            def obtain(comp, target, done, total):
                if args.assets_dir:
                    shutil.copyfile(assets / comp["archive"], target)
                    report("설치 파일 복사", done + comp["size"], total, 0)
                else:
                    download(base + comp["archive"], target, comp, report, done, total)
            slot = install.stage(raw, sig, obtain, report)
            if not state:
                shutil.copyfile(bundled("SnowHunting.exe"), install.root / "SnowHunting.exe")
            install.activate(slot)
            if not args.smoke_test:
                shortcut(install.root)
        elif not args.offline:
            _, newest = latest(install.repo, install.key)
            if version(newest) > version(current):
                report("업데이트 서명 확인 중", 0, 0, 0, current, newest)
                raw, sig, manifest = fetch_manifest(install.repo, newest, install.key)
                if slot_id(manifest) != state.get("rejected"):
                    base = f"https://github.com/{install.repo}/releases/download/v{newest}/"

                    def obtain(comp, target, done, total):
                        download(base + comp["archive"], target, comp, report, done, total)
                    slot = install.stage(raw, sig, obtain, report)
                    install.activate(slot)
    except Exception as exc:
        report(f"업데이트 실패 · 기존 버전으로 실행합니다: {type(exc).__name__}: {exc}", 0, 0, 0)
        install.recover()
        if not install.state():
            raise
    try:
        if install.state().get("pending"):
            report("설치 확인 완료 · 프로그램 준비 중", 0, 0, 0)
        if refresh_launcher(install) and not args.smoke_test:
            shortcut(install.root)
        return start_app(install, report, args.smoke_test)
    except Exception as exc:
        state = install.state()
        if not state.get("pending") or not state.get("previous"):
            raise
        report(f"실행 실패 · 이전 정상 버전 복원: {exc}", 0, 0, 0)
        install.recover()
        return start_app(install, report, args.smoke_test)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--install-root", type=Path)
    parser.add_argument("--installer", action="store_true")
    parser.add_argument("--assets-dir", type=Path, help="Use locally supplied signed component assets for offline installation")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--smoke-test", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    config = json.loads(bundled("release_config.json").read_text(encoding="utf-8"))
    args.installer = args.installer or bundled("release-assets/manifest.json").is_file()
    if args.check:
        from release_core import digest, verify_manifest
        if args.installer:
            assets = args.assets_dir or bundled("release-assets")
            manifest = verify_manifest((assets / "manifest.json").read_bytes(), (assets / "manifest.sig").read_bytes(),
                                       config["public_key"], config["repository"])
            for comp in manifest["components"].values() if args.assets_dir else ():
                archive = assets / comp["archive"]
                if archive.stat().st_size != comp["size"] or digest(archive) != comp["sha256"]:
                    raise ValueError("설치 프로그램 내부 파일 검증 실패")
        return 0
    root_path = args.install_root or Path(os.environ["LOCALAPPDATA"]) / "Programs/SnowHunting"
    data = Path(os.environ["LOCALAPPDATA"]) / "SnowHunting"
    data.mkdir(parents=True, exist_ok=True)
    with instance_lock(data / "launcher.lock"):
        import tkinter as tk
        from tkinter import ttk, messagebox
        from preview_theme import apply_theme
        from app_identity import prepare_process, apply_icon
        prepare_process()
        root = tk.Tk()
        apply_icon(root)
        root.withdraw()
        root.title("설원 자동 사냥 · 자동 업데이트")
        root.geometry("560x270")
        root.resizable(False, False)
        try:
            theme = json.loads((data / "beta.json").read_text(encoding="utf-8")).get("theme", "light")
        except (OSError, ValueError):
            theme = "light"
        apply_theme(root, theme)
        box = ttk.Frame(root, padding=24)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text="설원 자동 사냥 매크로", font=("맑은 고딕", 16, "bold")).pack(anchor="w")
        versions, status, details = (tk.StringVar() for _ in range(3))
        for variable in (versions, status):
            ttk.Label(box, textvariable=variable, wraplength=510).pack(anchor="w", pady=5)
        progress = ttk.Progressbar(box, maximum=100)
        progress.pack(fill="x", pady=8)
        ttk.Label(box, textvariable=details).pack(anchor="w")
        ttk.Label(box, text="완료 후 자동으로 실행됩니다.").pack(anchor="w", pady=12)
        root.protocol("WM_DELETE_WINDOW", lambda: None)
        events = Queue()

        def report(*event):
            events.put(("progress", event))
            if "실패" in event[0]:
                with (data / "updater.log").open("a", encoding="utf-8") as log:
                    log.write(time.strftime("%Y-%m-%d %H:%M:%S ") + event[0] + "\n")

        def worker():
            try:
                child = run(Installation(root_path, config["public_key"], config["repository"]), config, report, args)
                events.put(("done", child))
            except Exception as exc:
                events.put(("error", str(exc)))
        result = []

        def poll():
            try:
                while True:
                    kind, value = events.get_nowait()
                    if kind == "progress":
                        stage, done, total, speed, *ver = value
                        # Offline/no-update checks stay silent; display only a real update/install.
                        if ver:
                            versions.set(f"{ver[0]} → {ver[1]}")
                            root.deiconify()
                        status.set(stage)
                        if total:
                            percent = done / total * 100
                            progress["value"] = percent
                            details.set(f"{percent:.1f}% · {done/1024**2:.1f} / {total/1024**2:.1f} MB · {speed/1024**2:.1f} MB/s")
                    else:
                        if kind == "error":
                            messagebox.showerror("설원 자동 사냥", value, parent=root)
                        else:
                            result.append(value)
                            if root.state() == "normal":
                                status.set("업데이트 완료 · 프로그램이 실행되었습니다.")
                                root.after(700, root.destroy)
                                return
                        root.destroy()
                        return
            except Empty:
                pass
            root.after(50, poll)
        threading.Thread(target=worker, daemon=True).start()
        root.after(50, poll)
        root.mainloop()
        # Keep the process lock while the application runs, without keeping an updater window.
        return result[0].wait() if result else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        from tkinter import messagebox
        messagebox.showerror("설원 자동 사냥", str(exc))
        raise
