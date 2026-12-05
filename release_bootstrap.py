"""Stable shortcut target. Versioned controllers update without replacing running EXEs."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def main():
    root = Path(sys.executable).resolve().parent
    state = json.loads((root / "active.json").read_text(encoding="utf-8"))
    slot = state.get("previous") if state.get("pending") and state.get("previous") else state["current"]
    if not re.fullmatch(r"\d+\.\d+\.\d+-[a-f0-9]{16}", slot):
        raise ValueError("설치 정보가 올바르지 않습니다.")
    controller = root / "versions" / slot / "control/Updater.exe"
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    subprocess.Popen([str(controller), "--install-root", str(root), *sys.argv[1:]], cwd=root, env=env)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        from tkinter import messagebox
        messagebox.showerror("설원 자동 사냥", f"실행 실패: {exc}\n설치 프로그램으로 복구하세요.")
        raise
