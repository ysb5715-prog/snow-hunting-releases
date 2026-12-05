import argparse
import json
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

from PIL import Image

from inference import CLASSES, ROOT, Detector


def export(folder, confidence=0.25, size=960):
    if not 0 < confidence <= 1 or size not in (640, 960, 1280):
        raise ValueError("Confidence는 0 초과 1 이하, imgsz는 640/960/1280입니다.")
    images = sorted(p for p in folder.iterdir() if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp"})
    if not images:
        raise ValueError("선택 폴더에 이미지가 없습니다.")
    stems = [p.stem.casefold() for p in images]
    if len(stems) != len(set(stems)):
        raise ValueError("확장자가 다르고 이름이 같은 이미지가 있습니다. 별도 폴더로 분리하세요.")
    detector = Detector(ROOT / "runs/v2/weights/best.pt")
    output = ROOT / "auto_labels" / uuid4().hex
    output.mkdir(parents=True, exist_ok=False)
    labels = output / "labels"
    labels.mkdir()
    errors = []
    with ZipFile(output / "makesense.zip", "x", ZIP_DEFLATED) as archive:
        archive.writestr("labels.txt", "\n".join(CLASSES) + "\n")
        for index, path in enumerate(images, 1):
            try:
                with Image.open(path) as image:
                    result = detector.predict(image.convert("RGB"), confidence, size)
                lines = []
                for cls, coords in zip(result.boxes.cls.cpu().tolist(), result.boxes.xywhn.cpu().tolist()):
                    lines.append(str(int(cls)) + " " + " ".join(f"{v:.8f}" for v in coords))
                content = "\n".join(lines) + ("\n" if lines else "")
                name = path.stem + ".txt"
                (labels / name).write_text(content, encoding="utf-8")
                archive.writestr(name, content)
                print(f"[{index}/{len(images)}] {path.name}: {len(lines)} · {detector.hardware}", flush=True)
            except (OSError, ValueError) as exc:
                errors.append({"file": path.name, "error": str(exc)})
    (output / "manifest.json").write_text(json.dumps({
        "input": str(folder.resolve()), "confidence": confidence, "imgsz": size,
        "classes": CLASSES, "review_required": True, "errors": errors,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"검수용 출력: {output}\n읽기 실패: {len(errors)}", flush=True)
    return output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path)
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--imgsz", type=int, choices=[640, 960, 1280], default=960)
    args = parser.parse_args()
    if args.input is None:
        import tkinter as tk
        from tkinter import filedialog, simpledialog
        root = tk.Tk()
        root.withdraw()
        folder = filedialog.askdirectory(title="새 미라벨링 이미지 폴더")
        confidence = simpledialog.askfloat("자동 라벨", "Confidence (0 초과 1 이하)", initialvalue=args.conf,
                                           minvalue=0.001, maxvalue=1) if folder else None
        root.destroy()
        if confidence is None:
            return
        args.input, args.conf = Path(folder), confidence
    export(args.input, args.conf, args.imgsz)


if __name__ == "__main__":
    main()
