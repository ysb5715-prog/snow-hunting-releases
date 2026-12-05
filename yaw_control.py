"""Quantized yaw control driven by monotonic time, independent of image inference."""
from collections import deque
import math

CONTROL_PERIOD = 1 / 150
REFERENCE_FPS = 18
MAX_YAW_RATE = 420.


class YawControl:
    def __init__(self):
        self.position = 0.
        self.goal = 0.
        self.updated = None
        self.fraction = 0.
        self.history = deque([(-math.inf, 0.)], maxlen=192)

    def at_capture(self, captured):
        for at, position in reversed(self.history):
            if at <= captured:
                return position
        return self.history[0][1]

    def aim(self, offset):
        if offset * (self.goal - self.position) < 0:
            self.fraction = 0.
        self.goal = self.position + offset

    def cancel(self):
        self.goal = self.position
        self.fraction = 0.

    def counts(self, now, sensitivity, gain, limit):
        elapsed = CONTROL_PERIOD if self.updated is None else now - self.updated
        self.updated = now
        error = self.goal - self.position
        if not sensitivity or abs(error) <= max(.4, abs(sensitivity) * .55):
            self.fraction = 0.
            return 0
        # Skip missed control ticks instead of sending a larger catch-up pulse.
        dt = min(CONTROL_PERIOD * 1.2, max(0., elapsed))
        rate = min(MAX_YAW_RATE, abs(sensitivity) * limit * REFERENCE_FPS,
                   32 * gain * abs(error))
        distance = min(abs(error), rate * dt)
        wanted = math.copysign(distance, error) / sensitivity + self.fraction
        count = math.trunc(wanted)
        maximum = math.floor(abs(error / sensitivity) + .5)
        count = max(-maximum, min(maximum, count))
        self.fraction = wanted - count
        return count

    def sent(self, now, degrees):
        self.position += degrees
        self.history.append((now, self.position))
