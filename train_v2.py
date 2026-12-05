"""Train a separate v2 model, preserving the pilot weights."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent


def main():
    log_path = ROOT / "runs/v2.log"
    env = dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1")
    command = [str(Path(sys.executable).with_name("yolo.exe")), "detect", "train",
               f"model={ROOT / 'runs/pilot/weights/best.pt'}",
               f"data={ROOT / 'dataset/v2/snow.yaml'}", "epochs=30", "imgsz=960",
               "batch=1", "workers=0", "amp=False", f"project={ROOT / 'runs'}", "name=v2"]
    with log_path.open("xb", buffering=0) as log:
        result = subprocess.run(command + ["device=0"], cwd=ROOT, env=env, stdout=log, stderr=log)
        if result.returncode:
            text = log_path.read_text(encoding="utf-8", errors="replace").lower()
            if any(term in text for term in ("out of memory", "cuda error", "no kernel image")):
                log.write(b"\nGPU failed. Restarting v2 fine-tuning on CPU in v2_cpu.\n")
                command[-1] = "name=v2_cpu"
                result = subprocess.run(command + ["device=cpu"], cwd=ROOT, env=env, stdout=log, stderr=log)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
