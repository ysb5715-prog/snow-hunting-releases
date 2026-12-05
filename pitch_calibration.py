"""Store signed vertical mouse counts and partition a replay exactly."""
from dataclasses import dataclass

MAX_PITCH_COUNTS = 32767
MAX_STEP_COUNTS = 28


@dataclass(frozen=True)
class RespawnPitch:
    counts: int

    def __post_init__(self):
        if type(self.counts) is not int or abs(self.counts) > MAX_PITCH_COUNTS:
            raise ValueError(f"수직 이동량은 -{MAX_PITCH_COUNTS}~{MAX_PITCH_COUNTS} 사이의 정수 counts로 입력하세요.")

    @classmethod
    def load(cls, data):
        if not isinstance(data, dict) or data.get("counts") is None:
            raise ValueError("counts로 저장된 부활 피치 보정값이 없습니다.")
        return cls(data["counts"])

    def steps(self):
        sign = -1 if self.counts < 0 else 1
        remaining = abs(self.counts)
        while remaining:
            step = min(MAX_STEP_COUNTS, remaining)
            yield sign * step
            remaining -= step
