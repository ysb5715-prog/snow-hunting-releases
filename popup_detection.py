"""Locate modal headers first, then search for their own close buttons in client pixels."""
from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image


@dataclass(frozen=True)
class Popup:
    name: str
    button: tuple | None


def best_matches(frame, box, reference, scale, threshold, limit=1):
    x, y, right, bottom = box
    x, y = max(0, round(x)), max(0, round(y))
    region = frame[y:max(y, round(bottom)), x:max(x, round(right))]
    w, h = [max(1, round(n * scale)) for n in reference.shape[1::-1]]
    if region.shape[0] < h or region.shape[1] < w:
        return []
    sample = cv2.resize(reference, (w, h), interpolation=cv2.INTER_AREA)
    scores = cv2.matchTemplate(region, sample, cv2.TM_CCOEFF_NORMED)
    hits = []
    for _ in range(limit):
        _, score, _, (dx, dy) = cv2.minMaxLoc(scores)
        if score < threshold:
            break
        hits.append((x + dx + w // 2, y + dy + h // 2))
        scores[max(0,dy-h//2):dy+h//2+1, max(0,dx-w//2):dx+w//2+1] = -1.
    return hits


class PopupDetector:
    def __init__(self, path):
        def load(name):
            with Image.open(path(name)) as im:
                return np.array(im.convert("RGB"))

        event_path = path("event_popup.png")
        event = load("event_popup.png" if event_path and event_path.is_file() else "화면가리는개병신놈.png")
        self.title = event[12:42, 150:252]
        self.event_x = event[12:41, 29:57]

    def detect(self, image):
        w, h = image.size
        size = max(1, w // 5), max(1, h // 5)
        rgb = np.asarray(image.resize(size, Image.Resampling.NEAREST))
        sx, sy = w / size[0], h / size[1]
        mask = cv2.inRange(rgb, (36, 38, 45), (42, 44, 51))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, width, height = cv2.boundingRect(contour)
            scale = width * sx / 402
            if not .43 <= scale <= 2.6 or height < width * .11:
                continue
            left, top = round(x*sx), round(y*sy)
            header = np.asarray(image.crop((left, top, min(w, left+round(width*sx)),
                                            min(h, top+round(62*scale)+6))))
            def area(a, b):
                return (a * scale, 0, b * scale, header.shape[0])
            if best_matches(header, area(130, 272), self.title, scale, .80):
                buttons = best_matches(header, area(15, 70), self.event_x, scale, .80)
                return Popup("이벤트 참가", (left+buttons[0][0], top+buttons[0][1]) if buttons else None)

        return None
