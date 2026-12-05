"""Record signed hardware mouse dy while the respawn window has focus."""
from threading import Event, Thread
from time import perf_counter

from pitch_calibration import RespawnPitch


class PitchRecording:
    def __init__(self, source, generation, io, shortcut):
        self.source, self.generation, self.io, self.shortcut = source, generation, io, shortcut
        self.stop = Event()
        self.ready = False
        self.result = None
        self.error = None
        self.thread = Thread(target=self.run, name="snow-pitch-recording", daemon=True)
        self.thread.start()

    def frame(self):
        raw = self.source()
        if (raw and raw.frame is not None and raw.generation == self.generation
                and raw.capture_status == "연결됨" and 0 <= perf_counter()-raw.captured < .25):
            return raw

    def run(self):
        mouse = None
        try:
            while not self.stop.is_set():
                raw = self.frame()
                if raw and self.io.focused(raw.hwnd) and self.io.cursor_confined():
                    break
                self.stop.wait(.04)
            else:
                return
            hwnd = raw.hwnd
            mouse = self.shortcut.start_pitch_mouse(hwnd)
            self.ready = True
            while not self.stop.wait(.035) and self.io.focused(hwnd):
                if not self.io.cursor_confined():
                    raise ValueError("보정 중 Roblox 시프트락이 풀렸습니다.")
            self.result = RespawnPitch(mouse.snapshot())
        except (OSError, ValueError) as exc:
            self.error = str(exc)
        finally:
            if mouse:
                self.shortcut.stop_pitch_mouse(mouse)
