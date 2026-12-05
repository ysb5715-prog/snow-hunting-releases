"""User-calibrated ground contact relative to a screen reference point."""
from dataclasses import dataclass


@dataclass
class Anchor:
    size: tuple
    crosshair: tuple
    offset_normalized: tuple
    pitch: float
    fov: float
    reference_normalized: tuple = None

    def __post_init__(self):
        # Older saved calibrations contain pixel coordinates and a crosshair template.
        if self.reference_normalized is None:
            self.reference_normalized = (
                self.crosshair[0] / self.size[0],
                self.crosshair[1] / self.size[1],
            )

    @classmethod
    def calibrate(cls, frame, feet, pitch, fov, reference=None):
        width, height = frame.size
        if reference is None:
            reference = (width / 2, height / 2)
        if not all(0 <= point[0] < width and 0 <= point[1] < height
                   for point in (reference, feet)):
            raise ValueError("기준점과 발밑은 게임 화면 안에 있어야 합니다.")
        offset = ((feet[0] - reference[0]) / width,
                  (feet[1] - reference[1]) / height)
        normalized = (reference[0] / width, reference[1] / height)
        return cls(frame.size, reference, offset, pitch, fov, normalized)

    def locate(self, frame):
        width, height = frame.size
        reference = (self.reference_normalized[0] * width,
                     self.reference_normalized[1] * height)
        feet = (reference[0] + self.offset_normalized[0] * width,
                reference[1] + self.offset_normalized[1] * height)
        if not (0 <= feet[0] < width and 0 <= feet[1] < height):
            return None, "발밑 기준점이 화면 밖에 있음 · 재보정 필요"
        return feet, "조건부 유효 · 보정 당시 줌·피치·카메라 거리 가정"
