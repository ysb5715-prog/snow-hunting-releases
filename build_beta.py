"""Build the Korean-named single-file beta with the tested GPU environment."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
arguments = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--windowed",
             "--name", "설원자동사냥_베타_보정수정", "--distpath", str(ROOT.parent / "dist"),
             "--workpath", str(ROOT / "build"), "--specpath", str(ROOT / "build"),
             "--collect-data", "ultralytics", "--hidden-import", "mss.windows",
             "--exclude-module", "IPython", "--exclude-module", "pytest",
             "--exclude-module", "tensorboard"]
arguments += ["--icon", str(ROOT / "assets/snow_hunting.ico")]
for path in sorted((ROOT / "assets/weapons").glob("*.png")):
    arguments += ["--add-data", f"{path};assets/weapons"]
for name in ("icon_2.png", "snow_hunting.ico"):
    arguments += ["--add-data", f"{ROOT / 'assets' / name};assets"]
arguments += ["--add-data", f"{ROOT / 'runs/v2/weights/best.pt'};runs/v2/weights"]
for name in ("caved.png", "portaled.png", "화면가리는개병신놈.png"):
    path = ROOT / name
    if not path.exists():
        path = ROOT.parent / name
    arguments += ["--add-data", f"{path};."]
arguments.append(str(ROOT / "launch_beta.py"))
subprocess.run(arguments, cwd=ROOT, check=True)
