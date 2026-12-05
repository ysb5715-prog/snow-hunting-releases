"""Display-only letterboxing. Detection and calibration always use original pixels."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ImageTransform:
    source: tuple
    bounds: tuple

    @classmethod
    def fit(cls, source, viewport):
        sw, sh = source
        vw, vh = (max(1, int(n)) for n in viewport)
        scale = min(vw / sw, vh / sh)
        width, height = max(1, round(sw * scale)), max(1, round(sh * scale))
        return cls(source, ((vw-width)//2, (vh-height)//2, width, height))

    def to_source(self, x, y):
        left, top, width, height = self.bounds
        if not (left <= x < left+width and top <= y < top+height):
            return None
        return ((x-left)*self.source[0]/width, (y-top)*self.source[1]/height)
