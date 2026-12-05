from pathlib import Path
import sys

import torch
from ultralytics import YOLO

ROOT = Path(__file__).resolve().parent
if getattr(sys, "frozen", False) and Path(sys._MEIPASS).name == "_internal":
    # New onedir payload keeps models beside the EXE; legacy onefile embeds them.
    ROOT = Path(sys.executable).resolve().parent
CLASSES = ["monster_small", "monster_large", "monster_special", "portal", "cave"]


class Detector:
    def __init__(self, weights=ROOT / "runs/pilot/weights/best.pt"):
        self.weights = weights
        self.model = self.load()
        self.device = 0 if torch.cuda.is_available() else "cpu"
        self.reason = ""

    def load(self):
        model = YOLO(self.weights)
        if [model.names[i] for i in range(len(model.names))] != CLASSES:
            raise ValueError("모델 클래스 순서가 예상한 5개 클래스와 다릅니다.")
        return model

    @property
    def hardware(self):
        if self.device == 0:
            return f"GPU · {torch.cuda.get_device_name(0)}"
        return "CPU · " + (self.reason or "CUDA 사용 안 함")

    def predict(self, image, confidence, size):
        try:
            result = self.model.predict(image, conf=confidence, imgsz=size, device=self.device,
                                        verbose=False, save=False)[0]
            if self.device == 0:
                torch.cuda.synchronize()
            return result
        except RuntimeError as exc:
            if self.device == "cpu":
                raise
            self.reason = f"GPU 실패 후 CPU 전환 ({type(exc).__name__})"
            self.model = None
            torch.cuda.empty_cache()
            self.device = "cpu"
            self.model = self.load()
            return self.predict(image, confidence, size)
