"""Detect the cave title or portal transition in a Roblox client frame."""
from dataclasses import dataclass
import math

import cv2
import numpy as np
from PIL import Image


@dataclass(frozen=True)
class EntryStatus:
    visible: str | None = None
    last_seen: float = -math.inf
    reason: str | None = None

    def observe(self, reason, captured):
        return EntryStatus(reason, captured, reason) if reason else EntryStatus(
            None, self.last_seen, self.reason)

    def stop_reason(self, started):
        return self.visible or (self.reason if self.last_seen >= started else None)


def text_mask(rgb):
    return cv2.inRange(rgb, (112, 190, 227), (184, 248, 255))


class EntryDetector:
    def __init__(self, cave_path=None, portal_path=None):
        self.cave = self.load(cave_path)
        if self.cave is not None:
            self.cave = text_mask(self.cave)
            # The supplied crop has a few clipped cyan pixels just above the title.
            self.cave[:4] = 0
            points = cv2.findNonZero(self.cave)
            if points is None:
                self.cave = None
            else:
                x, y, w, h = cv2.boundingRect(points)
                self.cave = self.cave[y:y + h, x:x + w]
        portal = self.load(portal_path)
        self.portal = cv2.cvtColor(portal, cv2.COLOR_RGB2GRAY) if portal is not None else None
        self.size = None

    @staticmethod
    def load(path):
        if path is None:
            return None
        with Image.open(path) as image:
            return np.array(image.convert("RGB"))

    @staticmethod
    def variants(template, size, width_limit):
        if template is None:
            return [], size
        width, height = size
        reduction = min(1., width_limit / width)
        scaled_size = (max(1, round(width * reduction)), max(1, round(height * reduction)))
        base = height / 1017
        variants = []
        shapes = set()
        for scale in (1., base, base * .86, base * 1.14):
            shape = tuple(round(side * reduction * scale) for side in template.shape[::-1])
            if shape not in shapes and all(4 <= s <= limit for s, limit in zip(shape, scaled_size)):
                native = tuple(round(side * scale) for side in template.shape[::-1])
                variants.append((cv2.resize(template, shape, interpolation=cv2.INTER_AREA), native))
                shapes.add(shape)
        return variants, scaled_size

    @staticmethod
    def matches(frame, variants, threshold):
        return any(cv2.matchTemplate(frame, template, cv2.TM_CCOEFF_NORMED).max() >= threshold
                   for template in variants if all(s <= limit for s, limit in zip(template.shape, frame.shape)))

    def cave_matches(self, mask, small):
        # Locate candidate title positions cheaply, then validate the glyphs at full resolution.
        scale_x, scale_y = mask.shape[1] / small.shape[1], mask.shape[0] / small.shape[0]
        margin = round(max(scale_x, scale_y) * 3) + 4
        for coarse, fine in self.cave_variants:
            scores = cv2.matchTemplate(small, coarse, cv2.TM_CCOEFF_NORMED)
            _, score, _, (x, y) = cv2.minMaxLoc(scores)
            if score < .43:
                continue
            x, y = round(x * scale_x), round(y * scale_y)
            height, width = fine.shape
            region = mask[max(0, y - margin):y + height + margin, max(0, x - margin):x + width + margin]
            if self.matches(region, (fine,), .70):
                return True
        return False

    def detect(self, frame):
        if self.size != frame.size:
            self.size = frame.size
            cave_width = 512 if frame.width > 2200 else 384
            cave, self.cave_size = self.variants(self.cave, self.size, cave_width)
            portal, self.portal_size = self.variants(self.portal, self.size, 384)
            self.cave_variants = [(coarse, cv2.resize(self.cave, native, interpolation=cv2.INTER_AREA))
                                  for coarse, native in cave]
            self.portal_variants = [coarse for coarse, _ in portal]
            self.cave_min_mass = .60 * min((cv2.sumElems(t)[0] for t, _ in self.cave_variants), default=0)
        if self.cave_variants:
            mask = text_mask(np.asarray(frame))
            if cv2.countNonZero(mask) >= 100:
                small = cv2.resize(mask, self.cave_size, interpolation=cv2.INTER_AREA)
                if cv2.sumElems(small)[0] >= self.cave_min_mass and self.cave_matches(mask, small):
                    return "THE ICE CAVE 글씨 감지 · 자동 사냥 정지"
        if self.portal_variants:
            rgb = np.asarray(frame.resize(self.portal_size, Image.Resampling.BILINEAR, reducing_gap=2.))
            blue = cv2.inRange(rgb, (118, 190, 233), (239, 255, 255))
            if cv2.countNonZero(blue) >= min(t.size for t in self.portal_variants) * .35:
                gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
                if self.matches(gray, self.portal_variants, .80):
                    return "포털 전환 화면 감지 · 자동 사냥 정지"
        return None
