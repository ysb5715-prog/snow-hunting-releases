"""No-input GPU/inference/capture checks, shared by source and bundled execution."""
import json
from pathlib import Path
import sys
import time


def main():
    import mss
    import torch
    from PIL import Image
    from inference import Detector, ROOT
    model = Detector(ROOT / "runs/v2/weights/best.pt")
    frame = Image.new("RGB", (960, 640), "gray")
    model.predict(frame, .4, 960)
    timings = []
    for _ in range(8):
        begin = time.perf_counter()
        model.predict(frame, .4, 960)
        timings.append((time.perf_counter() - begin) * 1000)
    with mss.mss() as screen:
        monitor = screen.monitors[1]
        capture = screen.grab(dict(left=monitor["left"], top=monitor["top"], width=64, height=64))
    report = dict(python=sys.version, frozen=getattr(sys, "frozen", False), hardware=model.hardware,
                  cuda_available=torch.cuda.is_available(), cuda=torch.version.cuda, device=model.device,
                  classes=model.model.names, inference_ms=timings, capture_size=list(capture.size))
    output = Path(sys.argv[sys.argv.index("--diagnostics") + 1])
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print("DIAGNOSTICS_OK", flush=True)
